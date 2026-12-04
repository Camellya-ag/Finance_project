"""密码哈希与 JWT（拷自基项目 security.py 的 bcrypt 与 JWT 部分后修改，API 1.4）。

与基项目的差异：只有访问令牌（无 refresh、无 Cookie、无 RSA 密文密码）；载荷按 API 1.4
为 {user_id, username, user_type, employee_role 或 customer_level, exp}；有效期 24 小时；
剩余不足 12 小时由依赖层在响应头 X-Renewed-Token 返回新令牌。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import get_settings

JWT_ALGORITHM = "HS256"

# 用户名不存在时也做一次 bcrypt 校验，让两种失败耗时接近，避免据此枚举账号
_DUMMY_HASH = bcrypt.hashpw(b"timing-equalizer", bcrypt.gensalt()).decode()


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, password_hash: str | None) -> bool:
    """比对明文与 bcrypt 哈希。哈希缺失或格式异常一律返回 False。"""
    target = password_hash or _DUMMY_HASH
    try:
        ok = bcrypt.checkpw(plain.encode("utf-8"), target.encode("utf-8"))
    except ValueError:
        # bcrypt 5 对超过 72 字节的口令、格式错误的哈希抛 ValueError
        return False
    return ok and password_hash is not None


def create_access_token(
    *,
    user_id: int,
    username: str,
    user_type: str,
    employee_role: str | None,
    customer_level: str | None,
    now: datetime | None = None,
    expires_in: timedelta | None = None,
) -> str:
    s = get_settings()
    issued = now or datetime.now(UTC)
    payload: dict[str, Any] = {
        "user_id": user_id,
        "username": username,
        "user_type": user_type,
        "exp": issued + (expires_in or timedelta(hours=s.JWT_EXPIRE_HOURS)),
    }
    if user_type == "EMPLOYEE":
        payload["employee_role"] = employee_role
    else:
        payload["customer_level"] = customer_level
    return jwt.encode(payload, s.require_jwt_secret(), algorithm=JWT_ALGORITHM)


@dataclass(frozen=True)
class TokenClaims:
    user_id: int
    exp: datetime


class TokenError(Exception):
    """令牌缺失、过期、签名不对、载荷不全。对外统一 401，不区分原因。"""


def decode_access_token(token: str) -> TokenClaims:
    s = get_settings()
    try:
        payload = jwt.decode(
            token,
            s.require_jwt_secret(),
            algorithms=[JWT_ALGORITHM],  # 只接受 HS256，拒绝 alg=none 和算法混淆
            options={"require": ["exp", "user_id"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenError(type(exc).__name__) from None
    user_id = payload.get("user_id")
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise TokenError("bad user_id")
    return TokenClaims(user_id=user_id, exp=datetime.fromtimestamp(payload["exp"], tz=UTC))
