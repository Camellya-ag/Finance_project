"""工单服务（API 2.9，表设计 3.8，FR-606）：手工创建、列表查询、状态流转。

- 手工只能创建"投诉建议"（客户经理，名下）和"风评重做"（理财顾问，名下）；
- 流转的合法性由 workorder_states（共享契约）判定，本模块只做"谁能做"：
  assign/approve/reject/send_back 只能管理员（workorder.review），submit/request_info 只能
  当前处理人，resubmit 允许提交人本人、或客户本人对其名下（customer_id）工单
  （OQ-54，员工代录工单的驳回重提闭环）。这是人物级规则，没有权限码，不走 authorize。
- 每次迁移用条件更新防并发：UPDATE ... WHERE id=? AND status=?，影响 0 行视为状态已变，
  返回 400 且 flow_log 不动。flow_log 是整列读改写，并发安全依赖这个条件更新。
- 业务留痕工单（申购、赎回、转账、信息变更）由系统关闭，对它们调用流转接口一律 400。
- 事务提交之后再发布 work_order_change（system 来源）；回滚时不发，D7 的启动补偿兜底。
- handler_id 维护（状态图/表设计没有写明，属自行决定）：
  assign 取请求里的 handler_id；send_back 保留原处理人（退回给同一人）；
  resubmit 清空处理人（已驳回回到待处理，需重新分配）。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ForbiddenError, NotFoundError
from app.core.mask import mask_name, mask_phone
from app.core.security.principal import Principal
from app.model.entities import BizWorkOrder, FinCustomerProfile, SysUser
from app.model.enums import USER_STATUS_ACTIVE, RoleCode
from app.model.events import WorkOrderChangePayload
from app.service import workorder_states as st
from app.service.events import publish_event

logger = logging.getLogger(__name__)

ADMIN_ACTIONS = frozenset({"assign", "approve", "reject", "send_back"})
HANDLER_ACTIONS = frozenset({"submit", "request_info"})


# ---------------------------------------------------------------------------
# 创建
# ---------------------------------------------------------------------------
async def create_work_order(
    db: AsyncSession,
    principal: Principal,
    *,
    order_type: str,
    sub_type: str | None,
    customer_id: int,
    priority: str,
    biz_content: dict[str, Any] | None,
) -> BizWorkOrder:
    """手工创建工单。order_type 必须手工可建（路由已校验），对象级归属由路由的 authorize 保证。"""
    user = await db.get(SysUser, customer_id)
    if user is None or user.user_type != "CUSTOMER":
        raise NotFoundError("客户不存在")

    entry = st.flow_entry(None, "待处理", principal.user_id, "create")
    order = BizWorkOrder(
        work_order_no=st.new_work_order_no(),
        order_type=order_type,
        sub_type=sub_type,
        customer_id=customer_id,
        submitter_id=principal.user_id,
        handler_id=None,
        priority=priority,
        status="待处理",
        current_node="初审",
        biz_content=biz_content,
        flow_log=[entry],
    )
    db.add(order)
    await db.flush()
    await db.commit()
    await _publish_change(order, old_status=None, flow_seq=1)
    return order


# ---------------------------------------------------------------------------
# 列表
# ---------------------------------------------------------------------------
async def list_work_orders(
    db: AsyncSession,
    principal: Principal,
    *,
    status: str | None,
    statuses: tuple[str, ...] | None = None,
    order_type: str | None,
    offset: int,
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    """按角色定范围（API 2.9）：顾问、经理看名下客户的工单和指派给自己的；
    风控专员只看可疑交易上报；管理员看全部；客户只看本人名下（customer_id）的工单
    （OQ-54 修订 OQ-51：客户是工单的业务对象，员工代录的工单客户同样可见，
    原始需求表设计"按 customer_id 查询客户所有工单历史"）。

    status 精确匹配单个状态；statuses 匹配多个状态（对话工单查询的"待办"用它），两者同时给时以 status 为准。"""
    conds = []
    if principal.role in (RoleCode.ADVISOR, RoleCode.MANAGER):
        p = FinCustomerProfile.__table__.alias("scope_profile")
        conds.append(BizWorkOrder.customer_id.in_(
            select(p.c.customer_id).where(or_(p.c.advisor_id == principal.user_id, p.c.manager_id == principal.user_id))
        ) | (BizWorkOrder.handler_id == principal.user_id))
    elif principal.role == RoleCode.RISK_OFFICER:
        conds.append(BizWorkOrder.order_type == st.ALERT_TYPE)
    elif principal.role == RoleCode.CUSTOMER:
        conds.append(BizWorkOrder.customer_id == principal.user_id)
    # 管理员不加范围条件（风控已覆盖 staff 全部岗位）
    if status:
        conds.append(BizWorkOrder.status == status)
    elif statuses:
        conds.append(BizWorkOrder.status.in_(statuses))
    if order_type:
        conds.append(BizWorkOrder.order_type == order_type)

    base = select(BizWorkOrder).where(*conds)
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    rows = (
        await db.execute(
            base.order_by(BizWorkOrder.create_time.desc(), BizWorkOrder.id.desc()).offset(offset).limit(limit)
        )
    ).scalars().all()

    customer_ids = {o.customer_id for o in rows}
    customers: dict[int, SysUser] = {}
    if customer_ids:
        users = (await db.execute(select(SysUser).where(SysUser.id.in_(customer_ids)))).scalars().all()
        customers = {u.id: u for u in users}

    items = [_order_out(o, customers.get(o.customer_id)) for o in rows]
    return items, total


def _order_out(order: BizWorkOrder, customer: SysUser | None) -> dict[str, Any]:
    """列表项。客户姓名、手机号掩码（API 2.9）；biz_content、flow_log 原样返回（结构各异，不进只读库）。"""
    return {
        "id": order.id,
        "work_order_no": order.work_order_no,
        "order_type": order.order_type,
        "sub_type": order.sub_type,
        "customer_id": order.customer_id,
        "customer_name": mask_name(customer.real_name) if customer else None,
        "customer_phone": mask_phone(customer.phone) if customer else None,
        "submitter_id": order.submitter_id,
        "handler_id": order.handler_id,
        "reviewer_id": order.reviewer_id,
        "current_node": order.current_node,
        "priority": order.priority,
        "status": order.status,
        "biz_content": order.biz_content,
        "flow_log": order.flow_log,
        "alert_id": order.alert_id,
        "transaction_id": order.transaction_id,
        "create_time": order.create_time.isoformat() if order.create_time else None,
        "update_time": order.update_time.isoformat() if order.update_time else None,
    }


# ---------------------------------------------------------------------------
# 状态流转
# ---------------------------------------------------------------------------
async def transition_work_order(
    db: AsyncSession,
    principal: Principal,
    *,
    order_id: int,
    action: str,
    handler_id: int | None,
    note: str | None,
) -> BizWorkOrder:
    order = await db.get(BizWorkOrder, order_id)
    if order is None:
        raise NotFoundError("工单不存在")
    if order.order_type in st.BUSINESS_TRACE_TYPES:
        raise BadRequestError("业务留痕工单由系统自动流转，不能人工操作")

    # 操作人判定（API 2.9 的表）。人物级规则没有权限码，不走 authorize。
    if action in ADMIN_ACTIONS:
        if principal.role != RoleCode.ADMIN:
            raise ForbiddenError("只有管理员能执行该操作")
    elif action in HANDLER_ACTIONS:
        if order.handler_id != principal.user_id:
            raise ForbiddenError("只有当前处理人能执行该操作")
    elif action == "resubmit":
        # OQ-54：提交人本人可重新提交；客户本人可对其名下（customer_id）工单重新提交——
        # 员工代录的工单被驳回后，客户能补齐材料重提，闭环才真实可达。
        # 两个维度都是工单行内字段与 Token 身份比对，无请求体参数可注入。
        is_submitter = order.submitter_id == principal.user_id
        is_customer_owner = principal.role == RoleCode.CUSTOMER and order.customer_id == principal.user_id
        if not (is_submitter or is_customer_owner):
            raise ForbiddenError("只有提交人或客户本人能重新提交")
    else:
        raise BadRequestError(f"未知的工单操作：{action}")

    if action == "assign":
        if handler_id is None:
            raise BadRequestError("分配时必须指定处理人 handler_id")
        handler = await db.get(SysUser, handler_id)
        if handler is None or handler.user_type != "EMPLOYEE" or handler.status != USER_STATUS_ACTIVE:
            raise BadRequestError("处理人必须是启用中的员工")

    try:
        new_status, new_node = st.next_state(order.status, order.current_node, action)
    except st.IllegalTransition as e:
        raise BadRequestError(str(e)) from e

    old_status = order.status
    flow_log = list(order.flow_log or [])
    flow_log.append(st.flow_entry(old_status, new_status, principal.user_id, action, note))

    sets: dict[str, Any] = {
        "status": new_status,
        "current_node": new_node,
        "flow_log": flow_log,
    }
    if action == "assign":
        sets["handler_id"] = handler_id
    elif action in ("approve", "reject"):
        sets["reviewer_id"] = principal.user_id
    elif action == "resubmit":
        sets["handler_id"] = None

    result = await db.execute(
        update(BizWorkOrder).where(BizWorkOrder.id == order_id, BizWorkOrder.status == old_status).values(**sets)
    )
    if result.rowcount == 0:
        # 状态已被并发请求改掉：视为非法迁移，状态与 flow_log 都不变（本事务回滚）
        await db.rollback()
        raise BadRequestError("工单状态已变更，请刷新后重试")
    await db.commit()

    await db.refresh(order)
    await _publish_change(order, old_status=old_status, flow_seq=len(flow_log))
    return order


async def _publish_change(order: BizWorkOrder, *, old_status: str | None, flow_seq: int) -> None:
    """事务提交后发布 work_order_change（system 来源）。发布失败只记日志（D7 启动补偿兜底）。"""
    await publish_event(
        "work_order_change",
        "system",
        WorkOrderChangePayload(
            order_id=order.id,
            work_order_no=order.work_order_no,
            order_type=order.order_type,
            customer_id=order.customer_id,
            old_status=old_status,
            new_status=order.status,
            handler_id=order.handler_id,
            flow_seq=flow_seq,
        ),
    )
