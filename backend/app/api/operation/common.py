"""业务操作接口的公共部分：请求头 Idempotency-Key、金额与份额字段、请求体 user_id 核对。"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from fastapi import Header
from pydantic import BaseModel, Field

from app.core.exceptions import ForbiddenError
from app.core.security.principal import Principal

MAX_ID = 2**63 - 1

# 客户端生成的 UUID；只允许字母、数字、下划线、连字符（冒号留给服务端内部的键，如 "cf:" + 令牌）
IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="客户端生成的 UUID。同一个键重复提交返回第一次的结果",
    ),
]

Amount = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=2, allow_inf_nan=False)]
Shares = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=4, allow_inf_nan=False)]
CustomerId = Annotated[int, Field(ge=1, le=MAX_ID)]
ProductId = Annotated[int, Field(ge=1, le=MAX_ID)]


class OperationIn(BaseModel):
    """请求体里的 user_id 可以不传；传了且与令牌不一致返回 403（API 1.1）。"""

    user_id: int | None = Field(default=None, description="可不传；传了必须是当前登录用户")


def check_body_user(body: OperationIn, principal: Principal) -> None:
    if body.user_id is not None and body.user_id != principal.user_id:
        raise ForbiddenError("请求里的 user_id 与登录用户不一致")
