"""逐笔风控监测 RiskEngine（FR-601 至 FR-604，架构 4.5、4.6，表设计 3.4、3.7、3.8）。

对外接口
--------
    engine = RiskEngine(db)
    await engine.monitor(transaction_id)        # 监测一笔已有流水，返回 MonitorResult
    await engine.submit_and_monitor(new_txn)    # 写入一笔 source=监测提交 的流水并监测（/api/risk/monitor）
    await compensate_unmonitored()              # 启动补偿：近 7 天未监测的业务操作流水逐笔补跑
                                                #（D8 决定是否接 lifespan）

一笔监测在一个事务里完成：
1. UPDATE fin_transaction SET monitored_at=NOW() WHERE id=? AND monitored_at IS NULL，影响 1 行才继续；
   影响 0 行说明已监测过（或流水不存在），直接返回当时的结果（already_monitored=True），不重复出预警。
2. 组装上下文（本笔 + 366 天历史 + 客户属性 + 同证件账户 + 关联账户转出），跑 20 条规则。
   本笔金额为空（赎回受理时）时，按金额判断的规则跳过（表设计 3.4）。
3. 有命中：查 30 天同类历史（OQ-27）→ 分级（risk_grading.grade）→ 写 fin_risk_alert →
   系统账号建"可疑交易上报"工单（alert_id、transaction_id 都关联上）。
4. 提交。提交之后才把预警 ID 加进 Redis risk:alert:pending、发布 risk_alert 和新工单的 work_order_change；
   事务回滚时这些都不做，monitored_at 也随之回滚，补偿扫描会再跑。

"当时的结果"从库里还原：可疑交易上报工单的 transaction_id 指向被监测的流水，预警的 trigger_detail 存了命中明细。
没有命中的流水只留 monitored_at，还原结果为 hits=[]、alert=None。

监测失败由调用方决定怎么处理：OrderService 受理后的调用只记日志、不影响已受理的业务。
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_redis, get_sessionmaker
from app.core.exceptions import BadRequestError, NotFoundError
from app.model.entities import BizWorkOrder, FinCustomerProfile, FinProduct, FinRiskAlert, FinTransaction, SysUser
from app.model.enums import ALERT_LEVEL_TO_DB, DB_TO_ALERT_LEVEL
from app.model.events import RiskAlertPayload, WorkOrderChangePayload
from app.rules import AccountView, CustomerView, RuleContext, RuleHit, RulesConfig, TxnView, build_rules, evaluate_rules
from app.rules.config import get_rules_config
from app.rules.context import OUT, TRANSFER
from app.service import events as event_bus
from app.service import workorder_trace as trace
from app.service.risk_grading import Grade, grade
from app.service.workorder_states import ALERT_TYPE, flow_entry, new_work_order_no

logger = logging.getLogger("app.risk")
_TZ = ZoneInfo("Asia/Shanghai")

PENDING_KEY = "risk:alert:pending"
ALERT_SOURCE_RULE = "规则命中"
EXCLUDED_STATUSES = ("已撤单", "失败")  # 不参与规则统计的流水
TXN_TYPES = ("申购", "赎回", "转账", "分红", "定投")
DIRECTIONS = ("转入", "转出")
FUND_CHANNELS = ("账户", "现金")
SOURCE_MONITOR = "监测提交"
FUTURE_TOLERANCE = timedelta(minutes=5)


def now_bj() -> datetime:
    """北京时间，去掉时区（库里 DATETIME 存北京时间），精确到秒。"""
    return datetime.now(_TZ).replace(tzinfo=None, microsecond=0)


# ---------------------------------------------------------------------------
# 结果
# ---------------------------------------------------------------------------
class HitOut(BaseModel):
    rule_id: str
    rule_name: str
    risk_level: str
    detail: str


class AlertBrief(BaseModel):
    alert_id: int
    alert_no: str
    alert_level: str  # blue / yellow / red
    confidence: float
    work_order_no: str | None
    score: float | None = None  # 加权综合分（OQ-59），0–1
    score_detail: dict[str, Any] | None = None  # 权重、三项因子与固定置信度映射


class MonitorResult(BaseModel):
    transaction_id: int
    already_monitored: bool
    hits: list[HitOut]
    alert: AlertBrief | None


@dataclass(frozen=True)
class NewTransaction:
    """/api/risk/monitor 提交的一笔新交易。trade_time 为北京时间、不带时区。"""

    customer_id: int
    transaction_type: str
    trade_time: datetime
    operator_id: int
    amount: Decimal | None = None
    shares: Decimal | None = None
    product_id: int | None = None
    direction: str | None = None
    fund_channel: str = "账户"
    counterparty_account: str | None = None
    counterparty_name: str | None = None
    counterparty_region: str | None = None
    payer_name: str | None = None


@dataclass
class _Outcome:
    result: MonitorResult
    alert_payload: RiskAlertPayload | None = None
    changes: list[WorkOrderChangePayload] = field(default_factory=list)


@dataclass
class CompensationReport:
    scanned: int = 0
    monitored: int = 0
    alerts: int = 0
    failed: list[int] = field(default_factory=list)


def _view(t: FinTransaction) -> TxnView:
    return TxnView(
        id=t.id,
        customer_id=t.customer_id,
        transaction_type=t.transaction_type,
        trade_time=t.trade_time,
        amount=t.amount,
        shares=t.shares,
        product_id=t.product_id,
        direction=t.direction,
        fund_channel=t.fund_channel,
        counterparty_account=t.counterparty_account,
        counterparty_region=t.counterparty_region,
        payer_name=t.payer_name,
    )


def _hit_out(h: RuleHit) -> HitOut:
    return HitOut(**h.to_dict())


# ---------------------------------------------------------------------------
# 引擎
# ---------------------------------------------------------------------------
class RiskEngine:
    def __init__(self, db: AsyncSession, *, config: RulesConfig | None = None) -> None:
        self.db = db
        self.config = config or get_rules_config()
        self.rules = build_rules(self.config)

    async def record_suspicious_intent(self, customer_id: int, session_id: str, topic: str) -> FinRiskAlert:
        """保存客服可疑意图留痕，不生成工单。"""
        at = datetime.now(_TZ)
        alert = FinRiskAlert(
            alert_no=f"ALT{at:%Y%m%d%H%M%S}{secrets.token_hex(3)}",
            customer_id=customer_id,
            alert_source="可疑意图",
            alert_type="疑似洗钱",
            alert_level="低",
            confidence=Decimal("0.40"),
            trigger_rules=[],
            history_hits=[],
            transaction_ids=[],
            session_id=session_id,
            trigger_detail=json.dumps({"topic": topic, "count": 3}, ensure_ascii=False),
        )
        async with self.db.begin_nested():
            self.db.add(alert)
            await self.db.flush()
        await self.db.commit()
        return alert

    async def report_manual_suspicion(
        self, customer_id: int, reason: str, reporter_id: int, session_id: str | None = None
    ) -> tuple[FinRiskAlert, BizWorkOrder]:
        """风控专员人工上报可疑交易（验收修复 2026-12-09，需求 5.11 可疑上报——"上报客户A的可疑交易"）。

        与客服可疑意图留痕（record_suspicious_intent，不建工单）不同：人工主动上报是正式线索，
        生成"可疑意图"预警并同步创建"可疑交易上报"工单进入待处理队列，由风控专员处置。
        原因文本截断 200 字，不落账号等敏感信息（调用方已对对话做占位符脱敏）。
        """
        at = datetime.now(_TZ)
        alert = FinRiskAlert(
            alert_no=f"ALT{at:%Y%m%d%H%M%S}{secrets.token_hex(3)}",
            customer_id=customer_id,
            alert_source="可疑意图",
            alert_type="疑似洗钱",
            alert_level="低",
            confidence=Decimal("0.40"),
            trigger_rules=[],
            history_hits=[],
            transaction_ids=[],
            session_id=session_id,
            trigger_detail=json.dumps(
                {"topic": "人工上报", "reason": (reason or "")[:200], "reporter_id": reporter_id},
                ensure_ascii=False,
            ),
        )
        self.db.add(alert)
        await self.db.flush()
        order = BizWorkOrder(
            work_order_no=new_work_order_no(at),
            order_type=ALERT_TYPE,
            sub_type=alert.alert_type,
            customer_id=customer_id,
            submitter_id=reporter_id,
            current_node="初审",
            priority="普通",
            status="待处理",
            biz_content={
                "alert_no": alert.alert_no,
                "alert_level": "blue",
                "reason": (reason or "")[:200],
                "source": "人工上报",
            },
            flow_log=[flow_entry(None, "待处理", reporter_id, "create", "人工上报可疑交易：待核查线索", at=at)],
            alert_id=alert.id,
        )
        self.db.add(order)
        await self.db.flush()
        await self.db.commit()
        return alert, order

    # -- 对外 -----------------------------------------------------------------
    async def monitor(self, transaction_id: int) -> MonitorResult:
        outcome = await self._in_tx(lambda: self._monitor_locked(transaction_id))
        if outcome is None:
            return await self._replay(transaction_id)
        await self._after_commit(outcome)
        return outcome.result

    async def submit_and_monitor(self, new: NewTransaction) -> MonitorResult:
        """写入流水和监测在同一个事务里：监测失败时流水也不留下，不会出现未监测的"监测提交"流水。"""
        await self._validate_new(new)

        async def work() -> _Outcome | None:
            txn = FinTransaction(
                transaction_no=f"T{now_bj():%Y%m%d%H%M%S}{secrets.token_hex(4)}",
                customer_id=new.customer_id,
                product_id=new.product_id,
                transaction_type=new.transaction_type,
                direction=new.direction,
                fund_channel=new.fund_channel,
                amount=new.amount,
                shares=new.shares,
                fee=Decimal("0.00"),
                status="已确认",  # 监测提交的是已发生的交易，不走份额确认（share_confirm 只处理业务操作）
                operator_id=new.operator_id,
                counterparty_account=new.counterparty_account,
                counterparty_name=new.counterparty_name,
                counterparty_region=new.counterparty_region,
                payer_name=new.payer_name,
                source=SOURCE_MONITOR,
                trade_time=new.trade_time,
                confirm_time=new.trade_time,
            )
            self.db.add(txn)
            await self.db.flush()
            return await self._monitor_locked(txn.id)

        outcome = await self._in_tx(work)
        if outcome is None:  # pragma: no cover - 新插入的流水 monitored_at 一定为空
            raise RuntimeError("新提交的流水未能标记为已监测")
        await self._after_commit(outcome)
        return outcome.result

    # -- 事务 -----------------------------------------------------------------
    async def _in_tx(self, work: Callable[[], Awaitable[_Outcome | None]]) -> _Outcome | None:
        """保存点里做完全部写入，然后提交（与 OrderService 一致）。异常时保存点回滚，什么都不留下。"""
        async with self.db.begin_nested():
            outcome = await work()
        await self.db.commit()
        return outcome

    async def _monitor_locked(self, transaction_id: int) -> _Outcome | None:
        res = await self.db.execute(
            update(FinTransaction)
            .where(FinTransaction.id == transaction_id, FinTransaction.monitored_at.is_(None))
            .values(monitored_at=func.now())
            .execution_options(synchronize_session=False)
        )
        if res.rowcount != 1:
            return None
        txn = (
            await self.db.scalars(
                select(FinTransaction)
                .where(FinTransaction.id == transaction_id)
                .execution_options(populate_existing=True)
            )
        ).one()
        ctx = await self.build_context(txn)
        evaluation = evaluate_rules(ctx, self.rules)
        if not evaluation.hits:
            logger.info("风控监测 txn=%s 未命中 skipped=%s", txn.id, evaluation.skipped)
            return _Outcome(MonitorResult(transaction_id=txn.id, already_monitored=False, hits=[], alert=None))

        rule_ids = [h.rule_id for h in evaluation.hits]
        history = await self._history_hits(txn.customer_id, rule_ids)
        g = grade(
            rule_ids,
            has_history=bool(history),
            rule_levels={rid: spec.risk_level for rid, spec in self.config.rules.items()},
            config=self.config.grading,
        )
        alert = self._new_alert(txn, evaluation.hits, evaluation.skipped, g, history)
        self.db.add(alert)
        await self.db.flush()
        order, change = await self._create_report_order(alert, txn, g)
        logger.info(
            "风控监测 txn=%s 命中 %s → 预警 %s（%s），工单 %s",
            txn.id, rule_ids, alert.alert_no, g.level, order.work_order_no,
        )
        payload = RiskAlertPayload(
            alert_id=alert.id,
            alert_no=alert.alert_no,
            customer_id=alert.customer_id,
            alert_level=g.level,
            confidence=float(g.confidence),
            rule_ids=rule_ids,
            alert_source=ALERT_SOURCE_RULE,
            transaction_ids=list(alert.transaction_ids),
            score=float(g.score),
            score_detail=g.score_detail,
        )
        result = MonitorResult(
            transaction_id=txn.id,
            already_monitored=False,
            hits=[_hit_out(h) for h in evaluation.hits],
            alert=AlertBrief(
                alert_id=alert.id,
                alert_no=alert.alert_no,
                alert_level=g.level,
                confidence=float(g.confidence),
                work_order_no=order.work_order_no,
                score=float(g.score),
                score_detail=g.score_detail,
            ),
        )
        return _Outcome(result, payload, [change])

    async def _after_commit(self, outcome: _Outcome) -> None:
        payload = outcome.alert_payload
        if payload is None:
            return
        try:
            await get_redis().sadd(PENDING_KEY, payload.alert_id)
        except Exception:  # noqa: BLE001 - 库为准，Redis 失败不影响已提交的预警（消费端启动时从库补偿）
            logger.warning("预警 %s 加入 %s 失败", payload.alert_id, PENDING_KEY, exc_info=True)
        await event_bus.publish_event("risk_alert", "risk", payload)
        await trace.publish_changes(outcome.changes)

    # -- 上下文 ---------------------------------------------------------------
    async def build_context(self, txn: FinTransaction) -> RuleContext:
        user = await self.db.get(SysUser, txn.customer_id)
        profile = (
            await self.db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == txn.customer_id))
        ).first()
        customer = CustomerView(
            customer_id=txn.customer_id,
            real_name=user.real_name if user else None,
            birth_date=user.birth_date if user else None,
            open_date=user.open_date if user else None,
            annual_income=profile.annual_income if profile else None,
            is_pep=bool(profile.is_pep) if profile else False,
            identity_changed_at=profile.identity_changed_at if profile else None,
        )
        since = txn.trade_time - timedelta(days=self.config.history_days)
        history = (
            await self.db.scalars(
                select(FinTransaction)
                .where(
                    FinTransaction.customer_id == txn.customer_id,
                    FinTransaction.id != txn.id,
                    FinTransaction.trade_time >= since,
                    FinTransaction.trade_time <= txn.trade_time,
                    FinTransaction.status.not_in(EXCLUDED_STATUSES),
                )
                .order_by(FinTransaction.trade_time, FinTransaction.id)
            )
        ).all()

        same_id: tuple[AccountView, ...] = ()
        if user is not None:
            same_id = (AccountView(user.id, user.open_date, user.close_time),)
            if user.id_card:
                rows = (
                    await self.db.execute(
                        select(SysUser.id, SysUser.open_date, SysUser.close_time).where(
                            SysUser.user_type == "CUSTOMER", SysUser.id_card == user.id_card
                        )
                    )
                ).all()
                same_id = tuple(AccountView(r.id, r.open_date, r.close_time) for r in rows)

        linked: tuple[TxnView, ...] = ()
        if user is not None and txn.transaction_type == TRANSFER and txn.direction == OUT and txn.counterparty_account:
            linked = await self._linked_outflows(user, txn, since)

        return RuleContext(
            txn=_view(txn),
            customer=customer,
            history=tuple(_view(t) for t in history),
            same_id_accounts=same_id,
            linked_outflows=linked,
        )

    async def _linked_outflows(self, user: SysUser, txn: FinTransaction, since: datetime) -> tuple[TxnView, ...]:
        """同证件号或同手机号的其他客户（直接关联，不传递）向同一对手方账号的转出（RW-018）。"""
        conds = []
        if user.id_card:
            conds.append(SysUser.id_card == user.id_card)
        if user.phone:
            conds.append(SysUser.phone == user.phone)
        if not conds:
            return ()
        linked_ids = (
            await self.db.scalars(
                select(SysUser.id).where(SysUser.user_type == "CUSTOMER", SysUser.id != user.id, or_(*conds))
            )
        ).all()
        if not linked_ids:
            return ()
        rows = (
            await self.db.scalars(
                select(FinTransaction).where(
                    FinTransaction.customer_id.in_(linked_ids),
                    FinTransaction.transaction_type == TRANSFER,
                    FinTransaction.direction == OUT,
                    FinTransaction.counterparty_account == txn.counterparty_account,
                    FinTransaction.trade_time >= since,
                    FinTransaction.trade_time <= txn.trade_time,
                    FinTransaction.status.not_in(EXCLUDED_STATUSES),
                )
            )
        ).all()
        return tuple(_view(t) for t in rows)

    # -- 分级与落库 -------------------------------------------------------------
    async def _history_hits(self, customer_id: int, rule_ids: list[str]) -> list[dict[str, Any]]:
        """OQ-27：30 天内同一客户、规则命中来源、trigger_rules 与本次有交集的预警（表设计 3.7 的查询）。"""
        cond = text(
            "fin_risk_alert.create_time >= NOW() - INTERVAL :days DAY "
            "AND JSON_OVERLAPS(fin_risk_alert.trigger_rules, CAST(:rules AS JSON))"
        ).bindparams(days=self.config.grading.history_days, rules=json.dumps(rule_ids))
        rows = (
            await self.db.execute(
                select(FinRiskAlert.id, FinRiskAlert.trigger_rules)
                .where(FinRiskAlert.customer_id == customer_id, FinRiskAlert.alert_source == ALERT_SOURCE_RULE, cond)
                .order_by(FinRiskAlert.id)
            )
        ).all()
        wanted = set(rule_ids)
        return [{"alert_id": r.id, "rule": rule} for r in rows for rule in (r.trigger_rules or []) if rule in wanted]

    def _new_alert(
        self,
        txn: FinTransaction,
        hits: list[RuleHit],
        skipped: list[str],
        g: Grade,
        history: list[dict[str, Any]],
    ) -> FinRiskAlert:
        specs = self.config.rules
        lead = min(hits, key=lambda h: (specs[h.rule_id].priority, h.rule_id))  # 表设计 3.7：优先级最高那条的类型
        evidence = sorted({i for h in hits for i in h.evidence_ids} - {txn.id})
        detail = {
            "note": "待核查线索，不等于可疑结论，也不等于已报送（OQ-17）",
            "hits": [h.to_dict() for h in hits],
            "skipped_rules": skipped,
            "grade": {
                "by_count": g.by_count,
                "by_rule_level": g.by_rule_level,
                "has_history": bool(history),
                "history_window_days": self.config.grading.history_days,
                "score": float(g.score),
                "score_detail": g.score_detail,
            },
        }
        at = datetime.now(_TZ)
        return FinRiskAlert(
            alert_no=f"ALT{at:%Y%m%d%H%M%S}{secrets.token_hex(3)}",
            customer_id=txn.customer_id,
            alert_source=ALERT_SOURCE_RULE,
            alert_type=specs[lead.rule_id].alert_type,
            alert_level=ALERT_LEVEL_TO_DB[g.level],
            confidence=g.confidence,
            trigger_rules=[h.rule_id for h in hits],
            rule_version=self.config.rule_version,
            trigger_detail=json.dumps(detail, ensure_ascii=False),
            history_hits=history,
            transaction_ids=[txn.id, *evidence],
        )

    async def _create_report_order(
        self, alert: FinRiskAlert, txn: FinTransaction, g: Grade
    ) -> tuple[BizWorkOrder, WorkOrderChangePayload]:
        """系统账号建"可疑交易上报"工单，状态待处理，由风控专员处置（表设计 3.8）。"""
        sys_id = await trace.get_system_user_id(self.db)
        at = datetime.now(_TZ)
        order = BizWorkOrder(
            work_order_no=new_work_order_no(at),
            order_type=ALERT_TYPE,
            sub_type=alert.alert_type,
            customer_id=txn.customer_id,
            submitter_id=sys_id,
            current_node="初审",
            priority=self.config.grading.work_order_priority[g.level],
            status="待处理",
            biz_content={
                "alert_no": alert.alert_no,
                "transaction_no": txn.transaction_no,
                "alert_level": g.level,
                "rule_ids": list(alert.trigger_rules),
            },
            flow_log=[flow_entry(None, "待处理", sys_id, "create", "风控监测生成：待核查线索", at=at)],
            alert_id=alert.id,
            transaction_id=txn.id,
        )
        self.db.add(order)
        await self.db.flush()
        change = WorkOrderChangePayload(
            order_id=order.id,
            work_order_no=order.work_order_no,
            order_type=order.order_type,
            customer_id=order.customer_id,
            old_status=None,
            new_status=order.status,
            handler_id=None,
            flow_seq=1,
        )
        return order, change

    # -- 已监测过 -------------------------------------------------------------
    async def _replay(self, transaction_id: int) -> MonitorResult:
        txn = await self.db.get(FinTransaction, transaction_id)
        if txn is None:
            raise NotFoundError("交易不存在")
        order = (
            await self.db.scalars(
                select(BizWorkOrder)
                .where(BizWorkOrder.order_type == ALERT_TYPE, BizWorkOrder.transaction_id == transaction_id)
                .order_by(BizWorkOrder.id)
                .limit(1)
            )
        ).first()
        alert = await self.db.get(FinRiskAlert, order.alert_id) if order and order.alert_id else None
        if alert is None:
            return MonitorResult(transaction_id=transaction_id, already_monitored=True, hits=[], alert=None)
        detail = json.loads(alert.trigger_detail or "{}")
        grade_detail = detail.get("grade") or {}
        return MonitorResult(
            transaction_id=transaction_id,
            already_monitored=True,
            hits=[HitOut(**h) for h in detail.get("hits", [])],
            alert=AlertBrief(
                alert_id=alert.id,
                alert_no=alert.alert_no,
                alert_level=DB_TO_ALERT_LEVEL[alert.alert_level],
                confidence=float(alert.confidence),
                work_order_no=order.work_order_no if order else None,
                score=grade_detail.get("score"),
                score_detail=grade_detail.get("score_detail"),
            ),
        )

    # -- 新交易校验 -------------------------------------------------------------
    async def _validate_new(self, new: NewTransaction) -> None:
        """与 fin_transaction 的 CHECK 约束一致的校验，先给出 400 而不是让数据库报错。"""

        def bad(field_name: str, msg: str) -> BadRequestError:
            return BadRequestError(data={"errors": [{"field": field_name, "msg": msg}]})

        if new.transaction_type not in TXN_TYPES:
            raise bad("transaction_type", f"只能是 {'/'.join(TXN_TYPES)}")
        if new.fund_channel not in FUND_CHANNELS:
            raise bad("fund_channel", "只能是 账户/现金")
        if new.transaction_type == TRANSFER:
            if new.direction not in DIRECTIONS:
                raise bad("direction", "转账必须填写方向：转入/转出")
            if new.product_id is not None:
                raise bad("product_id", "转账不能有产品")
        else:
            if new.direction is not None:
                raise bad("direction", "只有转账才有方向")
            if new.product_id is None:
                raise bad("product_id", "申购、赎回等交易必须有产品")
        if new.amount is None and new.shares is None:
            raise bad("amount", "金额、份额至少填一个")
        for name, value in (("amount", new.amount), ("shares", new.shares)):
            if value is not None and value <= 0:
                raise bad(name, "必须大于 0")
        if new.trade_time > now_bj() + FUTURE_TOLERANCE:
            raise bad("timestamp", "交易时间不能晚于当前时间")

        user = await self.db.get(SysUser, new.customer_id)
        if user is None or user.user_type != "CUSTOMER":
            raise NotFoundError("客户不存在")
        if new.product_id is not None and await self.db.get(FinProduct, new.product_id) is None:
            raise NotFoundError("产品不存在")


# ---------------------------------------------------------------------------
# 启动补偿
# ---------------------------------------------------------------------------
async def compensate_unmonitored(
    *,
    since: datetime | None = None,
    limit: int | None = None,
    db: AsyncSession | None = None,
) -> CompensationReport:
    """找出 monitored_at 为空的业务操作流水逐笔补跑（架构 4.5）。

    since 默认为现在减 compensation.lookback_days（7 天），limit 默认 compensation.batch_size。
    每笔一个事务；不传 db 时每笔新开一个会话。某笔失败只记日志、跳过，下次补偿再试。
    本函数不在应用启动时自动执行，是否接入 lifespan 由 D8 决定。
    """
    cfg = get_rules_config()
    start = since or (now_bj() - timedelta(days=cfg.compensation_lookback_days))
    batch = limit or cfg.compensation_batch_size
    stmt = (
        select(FinTransaction.id)
        .where(
            FinTransaction.monitored_at.is_(None),
            FinTransaction.source == "业务操作",
            FinTransaction.trade_time >= start,
        )
        .order_by(FinTransaction.trade_time, FinTransaction.id)
        .limit(batch)
    )
    if db is not None:
        ids = list((await db.scalars(stmt)).all())
    else:
        async with get_sessionmaker()() as session:
            ids = list((await session.scalars(stmt)).all())

    report = CompensationReport(scanned=len(ids))
    for txn_id in ids:
        try:
            if db is not None:
                result = await RiskEngine(db).monitor(txn_id)
            else:
                async with get_sessionmaker()() as session:
                    result = await RiskEngine(session).monitor(txn_id)
        except Exception:  # noqa: BLE001 - 一笔失败不影响其他流水，下次补偿再试
            logger.exception("补偿监测失败 txn=%s", txn_id)
            report.failed.append(txn_id)
            continue
        if not result.already_monitored:
            report.monitored += 1
            report.alerts += 1 if result.alert else 0
    logger.info(
        "补偿监测：扫描 %s 笔，补跑 %s 笔，产生预警 %s 条，失败 %s 笔",
        report.scanned, report.monitored, report.alerts, len(report.failed),
    )
    return report


__all__ = [
    "PENDING_KEY",
    "AlertBrief",
    "CompensationReport",
    "HitOut",
    "MonitorResult",
    "NewTransaction",
    "RiskEngine",
    "compensate_unmonitored",
]
