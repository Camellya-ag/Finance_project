"""预警服务（API 2.8，FR-605，OQ-17、OQ-20，表设计 3.7、3.8）：列表、详情、处置、模拟报送。

- 状态机：未处理 → 处理中 → 已确认/已排除（OQ-20 风控专员一步处置），状态只能前进；
  报送是独立一列：已确认之后 未上报 → 模拟报送。非法操作 400 且状态不变。
- 规则命中的预警关联一张"可疑交易上报"工单：处置开工单跟着走，迁移规则只复用
  workorder_states（assign → submit），不写第二套。工单已到待审核或更后（被人工审核链路动过）就不动。
  可疑意图来源的预警没有关联工单，确认或排除时不动工单。
- 每次迁移用条件更新防并发（UPDATE ... WHERE id=? AND status=?），影响 0 行视为状态已变，
  回滚后返回 400。预警和关联工单在同一个事务里改完，要么都成要么都不成。
- 事务提交之后：从 Redis risk:alert:pending 移除（start/confirm/dismiss 都移，SREM 幂等；
  pending 集合语义是"待核查"，开工即算已在核查），并发布工单状态变化的 work_order_change（system 来源）。
  事务回滚时这两步都不做。
- 授权不在本模块：路由和 Agent 子图在调用前完成角色级与对象级判定（authorize + CustomerResource）。
  本模块只用 principal 记 handler_id（处置人）和 flow_log 的操作人。

处置记录：预警表只有处置人、结论、时间三列（表设计 3.7），没有逐步处置流水表。
详情的 handle_records 由预警自身字段还原（至多一条，含 action 推断），工单的流转记录在 work_order.flow_log 里。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_redis
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.mask import mask_bank_card, mask_name, mask_phone
from app.core.security.principal import Principal
from app.model.entities import BizWorkOrder, FinRiskAlert, FinTransaction, SysUser
from app.model.enums import ALERT_LEVEL_TO_DB, DB_TO_ALERT_LEVEL
from app.model.events import WorkOrderChangePayload
from app.service import workorder_states as st
from app.service import workorder_trace as trace
from app.service.risk_engine import ALERT_SOURCE_RULE, PENDING_KEY, now_bj

logger = logging.getLogger("app.alert")

HandleAction = Literal["start", "confirm", "dismiss", "report"]
ACTIONS: tuple[str, ...] = ("start", "confirm", "dismiss", "report")

# action → (允许的前置状态, 新状态)；report 单独处理（改的是 report_status）
_TRANSITIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "start": (("未处理",), "处理中"),
    "confirm": (("未处理", "处理中"), "已确认"),
    "dismiss": (("未处理", "处理中"), "已排除"),
}

_LEVEL_ORDER = case(
    (FinRiskAlert.alert_level == "高", 0),
    (FinRiskAlert.alert_level == "中", 1),
    else_=2,
)


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
def _customer_out(user: SysUser | None) -> dict[str, Any]:
    return {
        "customer_id": user.id if user else None,
        "customer_name": mask_name(user.real_name) if user else None,
        "customer_phone": mask_phone(user.phone) if user else None,
    }


def _list_item(alert: FinRiskAlert, user: SysUser | None) -> dict[str, Any]:
    return {
        "alert_id": alert.id,
        "alert_no": alert.alert_no,
        "customer": _customer_out(user),
        "alert_type": alert.alert_type,
        "alert_source": alert.alert_source,
        "alert_level": DB_TO_ALERT_LEVEL[alert.alert_level],
        "confidence": float(alert.confidence),
        "rule_ids": list(alert.trigger_rules or []),
        "status": alert.status,
        "report_status": alert.report_status,
        "create_time": alert.create_time.isoformat() if alert.create_time else None,
    }


async def list_alerts(
    db: AsyncSession,
    *,
    level: str | None = None,
    status: str | None = None,
    source: str | None = None,
    customer_id: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """预警列表：默认按级别从高到低（红、黄、蓝）、时间从新到旧。level 传 blue/yellow/red。"""
    conds = []
    if level:
        conds.append(FinRiskAlert.alert_level == ALERT_LEVEL_TO_DB.get(level, level))
    if status:
        conds.append(FinRiskAlert.status == status)
    if source:
        conds.append(FinRiskAlert.alert_source == source)
    if customer_id is not None:
        conds.append(FinRiskAlert.customer_id == customer_id)
    if date_from is not None:
        conds.append(FinRiskAlert.create_time >= date_from)
    if date_to is not None:
        conds.append(FinRiskAlert.create_time <= date_to)

    base = select(FinRiskAlert).where(*conds)
    total = int((await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    rows = (
        (
            await db.execute(
                base.order_by(_LEVEL_ORDER, FinRiskAlert.create_time.desc(), FinRiskAlert.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    customer_ids = {a.customer_id for a in rows}
    users: dict[int, SysUser] = {}
    if customer_ids:
        found = (await db.execute(select(SysUser).where(SysUser.id.in_(customer_ids)))).scalars().all()
        users = {u.id: u for u in found}
    return [_list_item(a, users.get(a.customer_id)) for a in rows], total


async def find_alert(db: AsyncSession, ref: str) -> FinRiskAlert | None:
    """按数字 ID 或 alert_no 找预警。纯数字优先按 ID；找不到再按编号查。"""
    ref = ref.strip()
    if ref.isdigit():
        alert = await db.get(FinRiskAlert, int(ref))
        if alert is not None:
            return alert
    return (
        await db.scalars(select(FinRiskAlert).where(FinRiskAlert.alert_no == ref))
    ).first()


async def _linked_order(db: AsyncSession, alert_id: int) -> BizWorkOrder | None:
    return (
        await db.scalars(
            select(BizWorkOrder)
            .where(BizWorkOrder.order_type == st.ALERT_TYPE, BizWorkOrder.alert_id == alert_id)
            .order_by(BizWorkOrder.id)
            .limit(1)
        )
    ).first()


def _transaction_out(txn: FinTransaction) -> dict[str, Any]:
    return {
        "transaction_id": txn.id,
        "transaction_no": txn.transaction_no,
        "transaction_type": txn.transaction_type,
        "direction": txn.direction,
        "amount": str(txn.amount) if txn.amount is not None else None,
        "shares": str(txn.shares) if txn.shares is not None else None,
        "status": txn.status,
        "trade_time": txn.trade_time.isoformat() if txn.trade_time else None,
        "counterparty_account": mask_bank_card(txn.counterparty_account),
        "counterparty_name": mask_name(txn.counterparty_name),
        "counterparty_region": txn.counterparty_region,
        "payer_name": mask_name(txn.payer_name),
    }


def _order_out(order: BizWorkOrder) -> dict[str, Any]:
    return {
        "id": order.id,
        "work_order_no": order.work_order_no,
        "order_type": order.order_type,
        "sub_type": order.sub_type,
        "priority": order.priority,
        "status": order.status,
        "current_node": order.current_node,
        "handler_id": order.handler_id,
        "reviewer_id": order.reviewer_id,
        "flow_log": order.flow_log,
        "create_time": order.create_time.isoformat() if order.create_time else None,
    }


def _handle_records(alert: FinRiskAlert) -> list[dict[str, Any]]:
    """处置记录。预警表只有 confirm/dismiss 时的三列（ck_alert_done），据此还原至多一条；start 不留痕。"""
    if alert.handle_time is None or alert.handle_result is None:
        return []
    action = {  # 终态反推动作；终态只能由 confirm/dismiss 到达
        "已确认": "confirm",
        "已排除": "dismiss",
    }.get(alert.status)
    if action is None:
        return []
    return [
        {
            "action": action,
            "status": alert.status,
            "handler_id": alert.handler_id,
            "handle_result": alert.handle_result,
            "handle_time": alert.handle_time.isoformat(),
        }
    ]


async def get_alert_detail(db: AsyncSession, alert_id: int) -> dict[str, Any]:
    # populate_existing：处置走条件更新（不走 ORM），同一会话里身份缓存可能是旧行
    alert = (
        await db.scalars(
            select(FinRiskAlert).where(FinRiskAlert.id == alert_id).execution_options(populate_existing=True)
        )
    ).first()
    if alert is None:
        raise NotFoundError("预警不存在")
    user = await db.get(SysUser, alert.customer_id)
    order = await _linked_order(db, alert.id)

    txn_ids = [int(x) for x in (alert.transaction_ids or [])]
    txns: dict[int, FinTransaction] = {}
    if txn_ids:
        rows = (await db.execute(select(FinTransaction).where(FinTransaction.id.in_(txn_ids)))).scalars().all()
        txns = {t.id: t for t in rows}

    try:
        trigger_detail = json.loads(alert.trigger_detail) if alert.trigger_detail else None
    except (TypeError, ValueError):
        trigger_detail = {"raw": alert.trigger_detail}

    return {
        **_list_item(alert, user),
        "trigger_detail": trigger_detail,
        "history_hits": list(alert.history_hits or []),
        "transactions": [_transaction_out(txns[tid]) for tid in txn_ids if tid in txns],
        "work_order": _order_out(order) if order else None,
        "rule_version": alert.rule_version,
        "handler_id": alert.handler_id,
        "handle_result": alert.handle_result,
        "handle_time": alert.handle_time.isoformat() if alert.handle_time else None,
        "handle_records": _handle_records(alert),
        "session_id": alert.session_id,
    }


# ---------------------------------------------------------------------------
# 处置
# ---------------------------------------------------------------------------
def _require_result(action: str, handle_result: str | None) -> str | None:
    """confirm/dismiss 必须给处置结论；start/report 忽略传入的结论。"""
    if action in ("confirm", "dismiss"):
        if not (handle_result or "").strip():
            raise BadRequestError("确认或排除时必须填写处置结论 handle_result")
        return handle_result.strip()
    return None


def _order_steps(order_status: str, action: str) -> tuple[tuple[str, ...], ...]:
    """预警处置动作对应的工单迁移序列（workorder_states 的迁移规则，不另写一套）。

    - start：待处理时 assign 一步到处理中。
    - confirm/dismiss：待处理时 assign + submit 两步到待审核；处理中时 submit 一步。
    - 工单已到待审核或更后（人工审核链路动过）就不动，返回空序列。
    """
    if action == "start":
        return (("assign",),) if order_status == "待处理" else ()
    if order_status == "待处理":
        return (("assign",), ("submit",))
    if order_status == "处理中":
        return (("submit",),)
    return ()


def _change_payload(order: BizWorkOrder, old_status: str) -> WorkOrderChangePayload:
    return WorkOrderChangePayload(
        order_id=order.id,
        work_order_no=order.work_order_no,
        order_type=order.order_type,
        customer_id=order.customer_id,
        old_status=old_status,
        new_status=order.status,
        handler_id=order.handler_id,
        flow_seq=len(order.flow_log),
    )


async def _apply_order_steps(
    db: AsyncSession,
    order: BizWorkOrder,
    steps: tuple[tuple[str, ...], ...],
    principal: Principal,
    at: datetime,
    note: str,
) -> WorkOrderChangePayload | None:
    """在同一个事务里把工单按迁移序列走完（一条条件更新），返回最后一条状态变化的载荷。"""
    if not steps:
        return None
    old_status = order.status
    status, node = order.status, order.current_node
    flow_log = list(order.flow_log or [])
    for (action,) in steps:
        new_status, new_node = st.next_state(status, node, action)
        flow_log.append(st.flow_entry(status, new_status, principal.user_id, action, note, at=at))
        status, node = new_status, new_node
    if any("assign" in step for step in steps):
        handler_id: int | None = principal.user_id  # 预警处置即领取：处理人就是处置人（本服务自定，见交接报告）
    else:
        handler_id = order.handler_id
    result = await db.execute(
        update(BizWorkOrder)
        .where(BizWorkOrder.id == order.id, BizWorkOrder.status == old_status)
        .values(status=status, current_node=node, flow_log=flow_log, handler_id=handler_id)
    )
    if result.rowcount == 0:
        raise BadRequestError("关联工单状态已变更，请刷新后重试")  # 由外层保存点回滚
    # 条件更新不走 ORM：手工同步内存状态，载荷按新状态组装
    order.status, order.current_node, order.handler_id, order.flow_log = status, node, handler_id, flow_log
    return _change_payload(order, old_status)


async def handle_alert(
    db: AsyncSession,
    principal: Principal,
    *,
    alert_id: int,
    action: str,
    handle_result: str | None = None,
) -> dict[str, Any]:
    """处置一条预警。action 与迁移见模块说明；非法操作抛 400 且状态不变。

    预警与工单的全部写入放在保存点里（与 RiskEngine 一致）：任何一步失败保存点回滚，
    外层事务不受牵连；条件更新影响 0 行时抛 400，由保存点回滚撤销本次写入。
    """
    if action not in ACTIONS:
        raise BadRequestError(f"未知的处置操作：{action}")
    result_text = _require_result(action, handle_result)
    order_payload: WorkOrderChangePayload | None = None

    async with db.begin_nested():
        alert = await db.get(FinRiskAlert, alert_id)
        if alert is None:
            raise NotFoundError("预警不存在")
        at = now_bj()
        if action == "report":
            if alert.status != "已确认":
                raise BadRequestError("只有已确认的预警才能模拟报送")
            res = await db.execute(
                update(FinRiskAlert)
                .where(
                    FinRiskAlert.id == alert_id,
                    FinRiskAlert.status == "已确认",
                    FinRiskAlert.report_status == "未上报",
                )
                .values(report_status="模拟报送")
            )
            if res.rowcount == 0:
                raise BadRequestError("预警已报送过，或状态已变更，请刷新后重试")
            # 报送不动工单（order_payload 保持 None）
        else:
            from_ok, new_status = _TRANSITIONS[action]
            if alert.status not in from_ok:
                raise BadRequestError(f"预警状态为{alert.status}，不能执行 {action}")
            sets: dict[str, Any] = {"status": new_status, "handler_id": principal.user_id}
            if action in ("confirm", "dismiss"):
                sets["handle_result"] = result_text
                sets["handle_time"] = at
            res = await db.execute(
                update(FinRiskAlert)
                .where(FinRiskAlert.id == alert_id, FinRiskAlert.status == alert.status)
                .values(**sets)
            )
            if res.rowcount == 0:
                raise BadRequestError("预警状态已变更，请刷新后重试")

            # 可疑意图来源的预警没有关联工单；规则命中的按迁移序列走工单
            if alert.alert_source == ALERT_SOURCE_RULE:
                order = await _linked_order(db, alert_id)
                if order is not None:
                    note = f"预警处置 {action}" + (f"：{result_text}" if result_text else "")
                    order_payload = await _apply_order_steps(
                        db, order, _order_steps(order.status, action), principal, at, note
                    )

    await db.commit()

    # 提交之后：移出待核查集合、发布工单变化；SREM 幂等，已经移走的再移不报错
    try:
        await get_redis().srem(PENDING_KEY, str(alert_id), alert_id)
    except Exception:  # noqa: BLE001 - 库为准，Redis 失败不影响已提交的处置
        logger.warning("预警 %s 移出 %s 失败", alert_id, PENDING_KEY, exc_info=True)
    if order_payload is not None:
        await trace.publish_changes([order_payload])

    detail = await get_alert_detail(db, alert_id)
    return {
        "alert_id": alert_id,
        "alert_no": alert.alert_no,
        "action": action,
        "status": detail["status"],
        "report_status": detail["report_status"],
        "handler_id": detail["handler_id"],
        "handle_result": detail["handle_result"],
        "handle_time": detail["handle_time"],
        "work_order_status": detail["work_order"]["status"] if detail["work_order"] else None,
        "work_order_no": detail["work_order"]["work_order_no"] if detail["work_order"] else None,
    }


__all__ = [
    "ACTIONS",
    "find_alert",
    "get_alert_detail",
    "handle_alert",
    "list_alerts",
]
