"""业务留痕工单（表设计 3.8，架构 4.4，FR-505、NFR-13）。

- 类型：产品申购、产品赎回、资金转账、信息变更（workorder_states.BUSINESS_TRACE_TYPES）。
- 创建：在业务受理的同一事务里，由调用方传入会话；submitter_id 为经办员工，申购、赎回、转账关联 transaction_id。
  flow_log 第一条是 create 记录（from 为空，见 workorder_states.flow_entry）。
- 关闭：系统账号（sys_user.username='system'）按 SYSTEM_CLOSE_ACTIONS 走 assign → submit → approve 三步到"已完成"，
  每步一条 flow_log；assign 时 handler_id、approve 时 reviewer_id 记为系统账号。
  转账、信息变更在受理的同一事务里关闭；申购、赎回在份额确认的同一事务里关闭（share_confirm.py）。
- 事件：每次状态变化产生一条 WorkOrderChangePayload，由调用方在事务提交后调用 publish_changes 发布
  （事务回滚时不发）。flow_seq 是这次迁移在 flow_log 里的序号（从 1 开始）。

本模块不判断"谁能做"：留痕工单不经人工流转，调用方（OrderService、份额确认任务）已完成授权。
人工工单的创建与流转在 workorder.py，不在这里。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.model.entities import BizWorkOrder, SysUser
from app.model.events import WorkOrderChangePayload
from app.service import events as event_bus
from app.service.workorder_states import (
    BUSINESS_TRACE_TYPES,
    SYSTEM_CLOSE_ACTIONS,
    flow_entry,
    new_work_order_no,
    next_state,
)

logger = logging.getLogger(__name__)
_TZ = ZoneInfo("Asia/Shanghai")

SYSTEM_USERNAME = "system"


class SystemAccountMissing(AppError):
    """系统账号不存在：留痕工单无法关闭，暂停办理（500），不静默跳过。"""

    http_status = 500
    code = 500
    default_message = "系统账号未初始化，暂停办理"


async def get_system_user_id(db: AsyncSession) -> int:
    uid = await db.scalar(select(SysUser.id).where(SysUser.username == SYSTEM_USERNAME))
    if uid is None:
        logger.error("系统账号 %s 不存在，留痕工单无法关闭", SYSTEM_USERNAME)
        raise SystemAccountMissing()
    return int(uid)


def _payload(order: BizWorkOrder, old_status: str | None) -> WorkOrderChangePayload:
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


async def create_trace_order(
    db: AsyncSession,
    *,
    order_type: str,
    customer_id: int,
    submitter_id: int,
    transaction_id: int | None = None,
    sub_type: str | None = None,
    biz_content: dict[str, Any] | None = None,
    note: str | None = None,
    now: datetime | None = None,
) -> tuple[BizWorkOrder, list[WorkOrderChangePayload]]:
    """在当前事务里插入一张"待处理"的留痕工单（只 flush，不提交）。"""
    if order_type not in BUSINESS_TRACE_TYPES:
        raise ValueError(f"不是业务留痕工单类型：{order_type}")
    at = now or datetime.now(_TZ)
    order = BizWorkOrder(
        work_order_no=new_work_order_no(at),
        order_type=order_type,
        sub_type=sub_type,
        customer_id=customer_id,
        submitter_id=submitter_id,
        current_node="初审",
        priority="普通",
        status="待处理",
        biz_content=biz_content,
        flow_log=[flow_entry(None, "待处理", submitter_id, "create", note, at=at)],
        transaction_id=transaction_id,
    )
    db.add(order)
    await db.flush()
    return order, [_payload(order, None)]


async def close_trace_order(
    db: AsyncSession,
    order: BizWorkOrder,
    *,
    system_user_id: int | None = None,
    note: str | None = None,
    now: datetime | None = None,
) -> list[WorkOrderChangePayload]:
    """系统账号把留痕工单从"待处理"走到"已完成"（三步，每步一条 flow_log）。只 flush，不提交。

    工单不在"待处理"时抛 IllegalTransition（由 next_state 判定），调用方据此知道已被处理过。
    """
    if order.order_type not in BUSINESS_TRACE_TYPES:
        raise ValueError(f"只能由系统关闭业务留痕工单：{order.order_type}")
    sys_id = system_user_id if system_user_id is not None else await get_system_user_id(db)
    at = now or datetime.now(_TZ)
    changes: list[WorkOrderChangePayload] = []
    status, node = order.status, order.current_node
    log = list(order.flow_log or [])
    for action in SYSTEM_CLOSE_ACTIONS:
        new_status, new_node = next_state(status, node, action)
        log.append(flow_entry(status, new_status, sys_id, action, note, at=at))
        order.status, order.current_node = new_status, new_node
        if action == "assign":
            order.handler_id = sys_id
        elif action == "approve":
            order.reviewer_id = sys_id
        order.flow_log = list(log)  # JSON 列整体赋值，ORM 才能感知变化
        changes.append(_payload(order, status))
        status, node = new_status, new_node
    await db.flush()
    return changes


async def find_trace_order_for_transaction(
    db: AsyncSession, transaction_id: int, *, for_update: bool = False
) -> BizWorkOrder | None:
    stmt = (
        select(BizWorkOrder)
        .where(BizWorkOrder.transaction_id == transaction_id, BizWorkOrder.order_type.in_(BUSINESS_TRACE_TYPES))
        .order_by(BizWorkOrder.id)
        .limit(1)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.scalars(stmt)).first()


async def publish_changes(changes: list[WorkOrderChangePayload]) -> None:
    """事务提交后调用：逐条发布 work_order_change。发布失败只记日志（events.publish_event 内处理）。"""
    for payload in changes:
        await event_bus.publish_event("work_order_change", "system", payload)
