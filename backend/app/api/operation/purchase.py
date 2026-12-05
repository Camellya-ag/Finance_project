"""POST /api/operation/purchase：申购（API 2.7）。请求头 Idempotency-Key 必填。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.operation.common import Amount, CustomerId, IdempotencyKey, OperationIn, ProductId, check_body_user
from app.core.database import get_db
from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.service.order import OrderService, PurchaseOp

router = APIRouter()


class PurchaseIn(OperationIn):
    customer_id: CustomerId
    product_id: ProductId
    amount: Amount


@router.post("/api/operation/purchase", response_model=ApiResponse[dict[str, Any]], summary="申购")
async def purchase(
    body: PurchaseIn,
    idempotency_key: IdempotencyKey,
    principal: Principal = Depends(require_permission("order.purchase")),
    db: AsyncSession = Depends(get_db),
):
    """金额 > 1 万元返回 pending_confirm，否则直接受理。适当性不通过 1005，低于起投金额 400。"""
    check_body_user(body, principal)
    op = PurchaseOp(customer_id=body.customer_id, product_id=body.product_id, amount=str(body.amount))
    result = await OrderService(db).submit(principal, op, idempotency_key=idempotency_key)
    return ok(result.model_dump())
