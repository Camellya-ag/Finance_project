"""PUT /api/operation/contact：更新联系信息（API 2.7，FR-501）。不需要二次确认，不要求幂等键。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.operation.common import CustomerId, OperationIn, check_body_user
from app.core.database import get_db
from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.service.order import ContactOp, OrderService

router = APIRouter()


class ContactIn(OperationIn):
    customer_id: CustomerId
    phone: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=128)
    address: str | None = Field(default=None, max_length=255)


@router.put("/api/operation/contact", response_model=ApiResponse[dict[str, Any]], summary="更新联系信息")
async def update_contact(
    body: ContactIn,
    principal: Principal = Depends(require_permission("order.contact")),
    db: AsyncSession = Depends(get_db),
):
    """至少填一项。写入后更新 identity_changed_at，生成并关闭"信息变更"工单，返回掩码后的新值。"""
    check_body_user(body, principal)
    op = ContactOp(customer_id=body.customer_id, phone=body.phone, email=body.email, address=body.address)
    result = await OrderService(db).update_contact(principal, op)
    return ok(result.model_dump())
