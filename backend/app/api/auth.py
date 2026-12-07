"""POST /api/auth/login（API 2.1、1.4）。没有注册、退出、刷新令牌接口。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import UnauthorizedError
from app.core.responses.responses import ApiResponse
from app.core.security.principal import issue_token, principal_from_user
from app.core.security.security import verify_password
from app.model.entities import SysUser
from app.model.enums import USER_STATUS_ACTIVE
from app.model.schemas import LoginData, LoginRequest, LoginUser

router = APIRouter(prefix="/api/auth", tags=["认证"])
logger = logging.getLogger("app.auth")

# 用户名不存在、密码错误、账号状态不是"正常"都返回这一句，不暴露账号是否存在（API 1.4）
_LOGIN_FAILED = "用户名或密码错误"
_BJ = timezone(timedelta(hours=8))


@router.post("/login", response_model=ApiResponse[LoginData], summary="登录")
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)) -> ApiResponse[LoginData]:
    user = (await db.scalars(select(SysUser).where(SysUser.username == body.username))).first()
    # 用户不存在时也跑一次 bcrypt（verify_password 内部用占位哈希），两种失败耗时接近
    password_ok = verify_password(body.password, user.password_hash if user else None)
    if user is None or not password_ok or user.status != USER_STATUS_ACTIVE:
        logger.info("登录失败 username=%s", body.username)
        raise UnauthorizedError(_LOGIN_FAILED)

    user.last_login_time = datetime.now(_BJ).replace(tzinfo=None)
    await db.commit()

    principal = principal_from_user(user)
    data = LoginData(
        access_token=issue_token(user),
        expires_in=get_settings().JWT_EXPIRE_HOURS * 3600,
        user=LoginUser(
            id=user.id,
            username=user.username,
            user_type=user.user_type,
            role=user.employee_role if user.user_type == "EMPLOYEE" else "客户",
            display_name=principal.display_name,
            real_name=user.real_name or "",
        ),
    )
    logger.info("登录成功 user_id=%s", user.id)
    return ApiResponse(data=data)
