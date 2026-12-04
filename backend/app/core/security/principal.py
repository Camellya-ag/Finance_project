"""当前请求的身份 Principal（架构 4.2，NFR-11）。

- 身份只来自 Authorization: Bearer 令牌里的 user_id；请求体里的 user_id / customer_id 只当待核对象。
- 每个请求都按主键重读 sys_user（基项目差异清单 Q11）：账号被禁用、冻结、注销后立即 401；
  岗位（employee_role）也以库里的当前值为准，不信令牌里的旧值。
- 令牌剩余有效期少于 JWT_RENEW_THRESHOLD_HOURS（默认 12 小时）时，在响应头 X-Renewed-Token
  返回一个新令牌（API 1.4）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import UnauthorizedError
from app.core.mask import mask_name
from app.core.security.security import TokenError, create_access_token, decode_access_token
from app.model.entities import SysUser
from app.model.enums import EMPLOYEE_ROLE_TO_CODE, USER_STATUS_ACTIVE, RoleCode

RENEWED_TOKEN_HEADER = "X-Renewed-Token"  # noqa: S105 - 响应头名称，不是口令

_bearer = HTTPBearer(auto_error=False, description="POST /api/auth/login 得到的 access_token")


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    user_type: str  # CUSTOMER / EMPLOYEE
    role: RoleCode | None  # 岗位对应的内置角色编码；岗位取值不认识时为 None（对象级判定一律拒绝）
    employee_role: str | None
    customer_id: int | None  # 客户本人时等于 user_id；员工为 None
    display_name: str

    @property
    def is_customer(self) -> bool:
        return self.user_type == "CUSTOMER"


def principal_from_user(user: SysUser) -> Principal:
    if user.user_type == "CUSTOMER":
        role: RoleCode | None = RoleCode.CUSTOMER
        customer_id: int | None = user.id
    else:
        role = EMPLOYEE_ROLE_TO_CODE.get(user.employee_role or "")
        customer_id = None
    return Principal(
        user_id=user.id,
        username=user.username,
        user_type=user.user_type,
        role=role,
        employee_role=user.employee_role,
        customer_id=customer_id,
        display_name=mask_name(user.real_name) or "",
    )


def issue_token(user: SysUser) -> str:
    return create_access_token(
        user_id=user.id,
        username=user.username,
        user_type=user.user_type,
        employee_role=user.employee_role,
        customer_level=user.customer_level,
    )


async def get_principal(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise UnauthorizedError("未认证")
    try:
        claims = decode_access_token(credentials.credentials)
    except TokenError:
        raise UnauthorizedError("登录已失效，请重新登录") from None

    user = await db.get(SysUser, claims.user_id, populate_existing=True)
    if user is None or user.status != USER_STATUS_ACTIVE:
        raise UnauthorizedError("登录已失效，请重新登录")

    threshold = timedelta(hours=get_settings().JWT_RENEW_THRESHOLD_HOURS)
    if claims.exp - datetime.now(UTC) < threshold:
        response.headers[RENEWED_TOKEN_HEADER] = issue_token(user)
    return principal_from_user(user)
