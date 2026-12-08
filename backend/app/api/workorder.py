"""工单接口（API 2.9，FR-501 工单创建、FR-606 状态机）。

- POST /api/workorder：手工只能创建"投诉建议"（客户经理，名下）和"风评重做"（理财顾问，名下），
  其余类型 400。角色级权限码 workorder.create.complaint / workorder.create.reassess，
  对象级归属统一走 authorize + CustomerResource。
- GET /api/workorder/list：顾问、经理看名下客户的工单和指派给自己的；风控专员看可疑交易上报；
  管理员看全部；客户只看本人名下（customer_id）的工单（OQ-54 修订 OQ-51，
  按原始需求"按 customer_id 查询客户所有工单历史"）。客户信息掩码。
- PUT /api/workorder/{id}：{action, handler_id?, note?}，操作人判定在 service/workorder.py。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import BadRequestError
from app.core.responses.responses import ApiResponse, PageData, PageParams, ok
from app.core.security.policy import CustomerResource, authorize, require_permission
from app.core.security.principal import Principal, get_principal
from app.service import workorder as workorder_svc

router = APIRouter(tags=["工单"])

_MAX_ID = 2**63 - 1

# order_type → 创建权限码（手工只能创建这两类，API 2.9）
CREATE_PERMISSION = {
    "投诉建议": "workorder.create.complaint",
    "风评重做": "workorder.create.reassess",
}

STATUSES = ("待处理", "处理中", "待审核", "已完成", "已驳回")


class WorkOrderCreateIn(BaseModel):
    order_type: str = Field(min_length=1, max_length=32)
    sub_type: str | None = Field(default=None, max_length=32)
    customer_id: int = Field(ge=1)
    priority: Literal["普通", "紧急", "特急"] = "普通"
    biz_content: dict[str, Any] | None = None


class WorkOrderTransitionIn(BaseModel):
    action: str = Field(min_length=1, max_length=32)
    handler_id: int | None = Field(default=None, ge=1)
    note: str | None = Field(default=None, max_length=500)


@router.post("/api/workorder", response_model=ApiResponse[dict], summary="创建工单（投诉建议/风评重做）")
async def create_work_order(
    body: WorkOrderCreateIn,
    principal: Principal = Depends(get_principal),  # 权限码按 order_type 而定，在函数体内判定
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    perm = CREATE_PERMISSION.get(body.order_type)
    if perm is None:
        raise BadRequestError("该类型工单由系统生成，不能手工创建")
    await authorize(principal, perm, CustomerResource(body.customer_id), db=db)
    order = await workorder_svc.create_work_order(
        db,
        principal,
        order_type=body.order_type,
        sub_type=body.sub_type,
        customer_id=body.customer_id,
        priority=body.priority,
        biz_content=body.biz_content,
    )
    return ok(
        {
            "id": order.id,
            "work_order_no": order.work_order_no,
            "order_type": order.order_type,
            "status": order.status,
            "create_time": order.create_time.isoformat() if order.create_time else None,
        }
    )


@router.get("/api/workorder/list", response_model=ApiResponse[PageData[dict]], summary="工单列表")
async def list_work_orders(
    page: PageParams = Depends(),
    status: Literal["待处理", "处理中", "待审核", "已完成", "已驳回"] | None = Query(None),
    order_type: str | None = Query(None, max_length=32),
    principal: Principal = Depends(require_permission("workorder.view")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[PageData[dict]]:
    items, total = await workorder_svc.list_work_orders(
        db, principal, status=status, order_type=order_type, offset=page.offset, limit=page.page_size
    )
    return ApiResponse(data=PageData(items=items, total=total, page=page.page, page_size=page.page_size))


@router.put("/api/workorder/{order_id}", response_model=ApiResponse[dict], summary="工单状态流转")
async def transition_work_order(
    body: WorkOrderTransitionIn,
    order_id: int = Path(gt=0, le=_MAX_ID),
    principal: Principal = Depends(require_permission("workorder.view")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """操作人按 API 2.9 的表：assign/approve/reject/send_back 只能管理员，submit/request_info
    只能当前处理人，resubmit 只能提交人。人物级判定没有权限码，统一在 service 里做；
    路由的 workorder.view 是入口权限，客户也有（OQ-51），但客户只能对本人提交的工单
    执行 resubmit——其余动作在 service 的人物级判定下天然不可能（客户不是员工做不了
    处理人，角色不是管理员做不了审批）。"""
    order = await workorder_svc.transition_work_order(
        db,
        principal,
        order_id=order_id,
        action=body.action,
        handler_id=body.handler_id,
        note=body.note,
    )
    return ok(
        {
            "id": order.id,
            "work_order_no": order.work_order_no,
            "status": order.status,
            "current_node": order.current_node,
        }
    )
