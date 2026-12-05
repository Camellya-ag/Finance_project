"""份额确认的演示处理（表设计 3.4、3.5，架构 4.4）。

真实场景要等到下一交易日；演示环境用 APScheduler 每分钟跑一次，把受理已满 demo_confirm_delay_seconds
（config_data/operation.yaml，默认 60 秒）的"待确认"申购、赎回流水确认掉。confirm_date 仍按真实规则计算并展示。

每笔流水单独一个事务：
1. 读产品最新净值，算出份额或金额与手续费（与种子数据同一口径，ROUND_HALF_UP）：
   申购：fee = amount × 申购费率%，shares = (amount − fee) ÷ nav
   赎回：gross = shares × nav，fee = gross × 赎回费率%，amount = gross − fee
2. UPDATE fin_transaction ... WHERE id=? AND status='待确认'：影响 0 行说明已被确认过，跳过。所以可重复执行，
   两个任务同时跑也只确认一次。
3. 更新持仓（先 SELECT ... FOR UPDATE）：申购加份额、成本，没有持仓时新建；赎回减份额并解冻，成本按比例减少，
   份额减到 0 时置"已清仓"。市值、盈亏按最新净值重算。
4. 系统账号关闭对应的留痕工单（workorder_trace.close_trace_order，三步）。
5. 提交后发布 work_order_change。

只处理 source='业务操作' 的流水：监测提交（/api/risk/monitor）和种子数据的流水不在这里确认。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_sessionmaker
from app.model.entities import FinHoldings, FinProduct, FinTransaction
from app.model.events import WorkOrderChangePayload
from app.service import workorder_trace as trace
from app.service.order import Q2, Q4, get_operation_config, now_bj
from app.service.workorder_states import IllegalTransition

logger = logging.getLogger("app.share_confirm")
_TZ = ZoneInfo("Asia/Shanghai")
JOB_ID = "share_confirm"


def _q(value: Decimal, exp: Decimal) -> Decimal:
    return value.quantize(exp, rounding=ROUND_HALF_UP)


class ShareConfirmError(RuntimeError):
    """数据不一致（如赎回的冻结份额不够扣），这一笔保持"待确认"并记错误日志，下一轮再试。"""


async def due_transaction_ids(
    db: AsyncSession, *, now: datetime | None = None, delay_seconds: int | None = None, limit: int | None = None
) -> list[int]:
    cfg = get_operation_config()
    delay = cfg.demo_confirm_delay_seconds if delay_seconds is None else delay_seconds
    cutoff = (now or now_bj()) - timedelta(seconds=delay)
    stmt = (
        select(FinTransaction.id)
        .where(
            FinTransaction.status == "待确认",
            FinTransaction.source == "业务操作",
            FinTransaction.transaction_type.in_(("申购", "赎回")),
            FinTransaction.trade_time <= cutoff,
        )
        .order_by(FinTransaction.trade_time, FinTransaction.id)
        .limit(limit or cfg.share_confirm_batch_size)
    )
    return list((await db.scalars(stmt)).all())


async def _lock_holding(db: AsyncSession, customer_id: int, product_id: int) -> FinHoldings | None:
    return (
        await db.scalars(
            select(FinHoldings)
            .where(FinHoldings.customer_id == customer_id, FinHoldings.product_id == product_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).first()


def _revalue(h: FinHoldings, nav: Decimal) -> None:
    h.current_value = _q(h.shares * nav, Q2)
    h.profit_loss = h.current_value - h.cost_amount
    h.profit_ratio = _q(h.profit_loss / h.cost_amount * 100, Q4) if h.cost_amount > 0 else Decimal("0.0000")


async def _apply_purchase(db: AsyncSession, txn: FinTransaction, shares: Decimal, nav: Decimal, now: datetime) -> None:
    h = await _lock_holding(db, txn.customer_id, txn.product_id)  # type: ignore[arg-type]
    if h is None:
        try:
            async with db.begin_nested():
                db.add(
                    FinHoldings(
                        customer_id=txn.customer_id,
                        product_id=txn.product_id,
                        shares=Decimal("0"),
                        frozen_shares=Decimal("0"),
                        cost_amount=Decimal("0"),
                        status="持有中",
                        first_buy_time=txn.trade_time,
                    )
                )
                await db.flush()
        except IntegrityError:
            pass  # 并发新建：另一个事务已建好，下面锁定读取它
        h = await _lock_holding(db, txn.customer_id, txn.product_id)  # type: ignore[arg-type]
        if h is None:  # pragma: no cover
            raise ShareConfirmError("持仓行创建失败")
    h.shares = h.shares + shares
    h.cost_amount = h.cost_amount + (txn.amount or Decimal(0))
    h.status = "持有中"
    if h.first_buy_time is None:
        h.first_buy_time = txn.trade_time
    h.last_trade_time = now
    _revalue(h, nav)


async def _apply_redeem(db: AsyncSession, txn: FinTransaction, nav: Decimal, now: datetime) -> None:
    shares = txn.shares or Decimal(0)
    h = await _lock_holding(db, txn.customer_id, txn.product_id)  # type: ignore[arg-type]
    if h is None or h.frozen_shares < shares or h.shares < shares:
        raise ShareConfirmError(f"赎回流水 {txn.id} 的冻结份额不足，无法确认")
    old_shares = h.shares
    h.shares = old_shares - shares
    h.frozen_shares = h.frozen_shares - shares
    h.cost_amount = _q(h.cost_amount * h.shares / old_shares, Q2) if h.shares > 0 else Decimal("0.00")
    h.status = "持有中" if h.shares > 0 else "已清仓"
    h.last_trade_time = now
    _revalue(h, nav)


async def confirm_one(db: AsyncSession, txn_id: int, *, now: datetime | None = None) -> bool:
    """确认一笔流水并提交，提交后发布工单事件。已确认过（或不再是"待确认"）时返回 False，不做任何改动。"""
    at = now or now_bj()
    changes: list[WorkOrderChangePayload] = []
    async with db.begin_nested():
        txn = await db.get(FinTransaction, txn_id, populate_existing=True)
        if txn is None or txn.status != "待确认" or txn.product_id is None:
            return False
        product = await db.get(FinProduct, txn.product_id)
        if product is None or product.nav is None or product.nav <= 0:
            raise ShareConfirmError(f"流水 {txn_id} 的产品没有有效净值")
        nav = Decimal(product.nav)

        values: dict[str, Any] = {"status": "已确认", "nav": nav, "confirm_time": at}
        if txn.transaction_type == "申购":
            amount = txn.amount or Decimal(0)
            fee = _q(amount * Decimal(product.purchase_fee_rate) / 100, Q2)
            shares = _q((amount - fee) / nav, Q4)
            if shares <= 0:
                raise ShareConfirmError(f"申购流水 {txn_id} 折算份额为 0")
            values.update(shares=shares, fee=fee)
        else:
            shares = txn.shares or Decimal(0)
            gross = shares * nav
            fee = _q(gross * Decimal(product.redeem_fee_rate) / 100, Q2)
            amount = _q(gross - fee, Q2)
            if amount <= 0:  # 份额极小时手续费不收，金额至少 0.01 元（金额必须为正，ck_txn_num）
                fee = Decimal("0.00")
                amount = gross.quantize(Q2, rounding=ROUND_UP)
            values.update(amount=amount, fee=fee)

        res = await db.execute(
            update(FinTransaction)
            .where(FinTransaction.id == txn_id, FinTransaction.status == "待确认")
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if res.rowcount != 1:
            return False  # 另一个任务刚确认了它
        txn = await db.get(FinTransaction, txn_id, populate_existing=True)
        assert txn is not None
        if txn.transaction_type == "申购":
            await _apply_purchase(db, txn, values["shares"], nav, at)
        else:
            await _apply_redeem(db, txn, nav, at)

        order = await trace.find_trace_order_for_transaction(db, txn_id, for_update=True)
        if order is None:
            logger.warning("流水 %s 没有对应的留痕工单", txn_id)
        else:
            try:
                changes = await trace.close_trace_order(
                    db, order, note="份额确认完成", now=at.replace(tzinfo=_TZ)
                )
            except IllegalTransition:
                logger.info("工单 %s 已不在待处理，不再关闭", order.work_order_no)
        await db.flush()
    await db.commit()
    await trace.publish_changes(changes)
    return True


async def run_share_confirm(
    db: AsyncSession, *, now: datetime | None = None, delay_seconds: int | None = None
) -> int:
    """确认所有到期的"待确认"流水，返回本轮确认的笔数。单笔失败只记日志，不影响其他笔。"""
    at = now or now_bj()
    confirmed = 0
    for txn_id in await due_transaction_ids(db, now=at, delay_seconds=delay_seconds):
        try:
            if await confirm_one(db, txn_id, now=at):
                confirmed += 1
        except Exception:  # noqa: BLE001 - 一笔失败不能拖住整批
            logger.exception("份额确认失败 transaction_id=%s", txn_id)
    await db.commit()  # 结束本轮事务（失败的那几笔已回滚到各自的保存点），释放行锁
    if confirmed:
        logger.info("份额确认完成 %s 笔", confirmed)
    return confirmed


async def share_confirm_job() -> None:
    """APScheduler 调用的入口：自己开一个会话。"""
    try:
        async with get_sessionmaker()() as db:
            await run_share_confirm(db)
    except Exception:  # noqa: BLE001 - 定时任务不能因异常退出
        logger.exception("份额确认任务异常")


def start_share_confirm_scheduler():
    """在 lifespan 里调用。配置里关掉时返回 None。"""
    cfg = get_operation_config()
    if not cfg.share_confirm_enabled:
        logger.info("份额确认任务已关闭（operation.yaml share_confirm.enabled=false）")
        return None
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
    scheduler.add_job(
        share_confirm_job,
        "interval",
        seconds=cfg.share_confirm_interval_seconds,
        id=JOB_ID,
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.start()
    logger.info("份额确认任务已启动，每 %s 秒一次", cfg.share_confirm_interval_seconds)
    return scheduler


def stop_share_confirm_scheduler(scheduler) -> None:
    if scheduler is not None:
        scheduler.shutdown(wait=False)
