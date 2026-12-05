"""GET /api/operation/transaction/{transaction_no}：交易进度（API 2.7，FR-109）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.service.order import OrderService

router = APIRouter()


@router.get(
    "/api/operation/transaction/{transaction_no}",
    response_model=ApiResponse[dict[str, Any]],
    summary="交易进度",
)
async def get_transaction(
    transaction_no: str = Path(min_length=1, max_length=64),
    principal: Principal = Depends(require_permission("transaction.view")),
    db: AsyncSession = Depends(get_db),
):
    """客户只能看本人，理财顾问、客户经理看名下，风控专员、管理员看全部。"""
    result = await OrderService(db).get_transaction(principal, transaction_no)
    return ok(result.model_dump())
