"""POST /api/operation/confirm：二次确认（API 2.7、第五节，FR-504）。

请求体只有 confirm_token，其他字段一律 400：执行时只用令牌里存下的参数，"确认后换参数"不可能发生。
角色级与对象级判定都在服务里做（令牌对应的操作决定权限码），这里只要求已登录。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.responses.responses import ApiResponse, ok
from app.core.security.principal import Principal, get_principal
from app.service.order import OrderService

router = APIRouter()


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_token: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/api/operation/confirm", response_model=ApiResponse[dict[str, Any]], summary="二次确认")
async def confirm(
    body: ConfirmIn,
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
):
    """令牌失效 400"确认已失效，请重新发起"；确认人不是经办人 403（令牌保留）；再查适当性不通过 1005。"""
    result = await OrderService(db).confirm(principal, body.confirm_token)
    return ok(result.model_dump())
