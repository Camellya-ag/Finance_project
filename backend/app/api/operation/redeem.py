"""POST /api/operation/redeem：赎回（API 2.7）。请求头 Idempotency-Key 必填，不做适当性检查（FR-209）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.operation.common import CustomerId, IdempotencyKey, OperationIn, ProductId, Shares, check_body_user
from app.core.database import get_db
from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.service.order import OrderService, RedeemOp

router = APIRouter()


class RedeemIn(OperationIn):
    customer_id: CustomerId
    product_id: ProductId
    shares: Shares


@router.post("/api/operation/redeem", response_model=ApiResponse[dict[str, Any]], summary="赎回")
async def redeem(
    body: RedeemIn,
    idempotency_key: IdempotencyKey,
    principal: Principal = Depends(require_permission("order.redeem")),
    db: AsyncSession = Depends(get_db),
):
    """份额 > 1 万份返回 pending_confirm。可赎回份额（持有 − 冻结）不足返回 400。"""
    check_body_user(body, principal)
    op = RedeemOp(customer_id=body.customer_id, product_id=body.product_id, shares=str(body.shares))
    result = await OrderService(db).submit(principal, op, idempotency_key=idempotency_key)
    return ok(result.model_dump())
