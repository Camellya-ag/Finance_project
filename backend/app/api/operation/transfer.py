"""POST /api/operation/transfer：转账（只做转出，API 2.7）。请求头 Idempotency-Key 必填。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.operation.common import Amount, CustomerId, IdempotencyKey, OperationIn, check_body_user
from app.core.database import get_db
from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.service.order import OrderService, TransferOp

router = APIRouter()


class TransferIn(OperationIn):
    customer_id: CustomerId
    amount: Amount
    counterparty_account: str = Field(min_length=4, max_length=64, pattern=r"^[0-9A-Za-z-]+$")
    counterparty_name: str = Field(min_length=1, max_length=128)
    counterparty_region: str | None = Field(default=None, max_length=64)


@router.post("/api/operation/transfer", response_model=ApiResponse[dict[str, Any]], summary="转账（转出）")
async def transfer(
    body: TransferIn,
    idempotency_key: IdempotencyKey,
    principal: Principal = Depends(require_permission("order.transfer")),
    db: AsyncSession = Depends(get_db),
):
    """金额 > 5 万元返回 pending_confirm。受理即"已确认"，资金转账工单同时关闭。"""
    check_body_user(body, principal)
    op = TransferOp(
        customer_id=body.customer_id,
        amount=str(body.amount),
        counterparty_account=body.counterparty_account,
        counterparty_name=body.counterparty_name,
        counterparty_region=body.counterparty_region,
    )
    result = await OrderService(db).submit(principal, op, idempotency_key=idempotency_key)
    return ok(result.model_dump())
