# 导入用途说明
# base64 / binascii：登录请求体 password 字段的标准 Base64 解码。
# bcrypt：users.password_hash 的写入与校验。
# jwt（PyJWT）：签发与校验 HS256 访问令牌。
# cryptography：RSA-OAEP-SHA256 解密前端加密的密码。
# HTTPBearer / Depends：FastAPI 从 Authorization 头解析 Bearer token。
# get_db / User：按 JWT 的 sub（用户 id）加载当前登录用户。

"""103001 鉴权核心：RSA 密文密码、bcrypt 存库、JWT、get_current_user。

流程概要：
1. 登录/注册：decrypt_password_cipher → verify_password / hash_password。
2. 成功：create_access_token(user_id)，载荷仅 sub + exp（不含 roles）。
3. 业务接口：main.py 对 router 挂载 Depends(get_current_user)；auth 路由在白名单外单独注册且不挂此依赖。

环境变量：JWT_SECRET、JWT_ACCESS_EXPIRE_MINUTES（或 JWT_EXPIRE_MINUTES）、JWT_REFRESH_EXPIRE_DAYS、AUTH_RSA_PRIVATE_KEY（见 103101 需求整理 §10）。
未配置私钥时进程内生成临时 RSA，重启后公钥会变，前端需重新拉 public-key。
"""

import base64
import binascii
import logging
import os
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.system.models_users import User

logger = logging.getLogger(__name__)

# auto_error=False：无 Authorization 时返回 None，由 get_current_user 统一抛 401，避免框架默认英文错误。
_bearer = HTTPBearer(auto_error=False)

# 进程内缓存 RSA 密钥对；init_security() 或首次加解密时加载。
_PRIVATE_KEY = None
_PUBLIC_KEY_PEM: str | None = None

JWT_SECRET = os.getenv("JWT_SECRET", "dev-jwt-secret-change-in-production")
JWT_ACCESS_EXPIRE_MINUTES = int(
    os.getenv("JWT_ACCESS_EXPIRE_MINUTES") or os.getenv("JWT_EXPIRE_MINUTES", "1440")
)
JWT_REFRESH_EXPIRE_DAYS = int(os.getenv("JWT_REFRESH_EXPIRE_DAYS", "7"))
JWT_ALGORITHM = "HS256"

JWT_TYP_ACCESS = "access"
JWT_TYP_REFRESH = "refresh"


def validate_production_settings() -> None:
    """生产环境拒绝开发用 JWT 密钥和非 HTTPS 的刷新 Cookie 配置。"""
    if os.getenv("APP_ENV", "development").lower() not in ("production", "prod"):
        return
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 32 or secret == "dev-jwt-secret-change-in-production":
        raise RuntimeError("生产环境必须设置至少 32 个字符的 JWT_SECRET")
    if os.getenv("COOKIE_SECURE", "false").lower() not in ("1", "true", "yes"):
        raise RuntimeError("生产环境必须启用 COOKIE_SECURE")

# 解密后的明文密码长度（与前端表单、scheme.auth 一致，按 Unicode 码点计）。
PLAIN_PASSWORD_MIN = 8
PLAIN_PASSWORD_MAX = 16


def _load_rsa_keys() -> None:
    """加载 AUTH_RSA_PRIVATE_KEY，或开发环境生成 2048 位临时私钥并导出 PEM 公钥。"""
    global _PRIVATE_KEY, _PUBLIC_KEY_PEM
    if _PRIVATE_KEY is not None:
        return
    pem = os.getenv("AUTH_RSA_PRIVATE_KEY")
    if pem:
        # .env 里多行 PEM 常用 \\n 占位，此处还原为真实换行。
        pem = pem.replace("\\n", "\n").strip()
        _PRIVATE_KEY = serialization.load_pem_private_key(pem.encode(), password=None)
    else:
        logger.warning("未设置 AUTH_RSA_PRIVATE_KEY，使用进程内临时 RSA 密钥（仅适合本地开发）")
        _PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = _PRIVATE_KEY.public_key()
    _PUBLIC_KEY_PEM = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def get_public_key_pem() -> str:
    """供 GET /api/v1/auth/public-key 返回；前端用同一套 OAEP-SHA256 加密 password。"""
    _load_rsa_keys()
    assert _PUBLIC_KEY_PEM is not None
    return _PUBLIC_KEY_PEM


def decrypt_password_cipher(cipher_b64: str) -> str:
    """将请求 JSON 中的 password（Base64 密文）解密为明文。

    任一步失败均 422 +「密码格式无效」，响应中不回显密码内容。
    """
    _load_rsa_keys()
    try:
        cipher_bytes = base64.b64decode(cipher_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(status_code=422, detail="密码格式无效") from exc
    try:
        plain_bytes = _PRIVATE_KEY.decrypt(  # type: ignore[union-attr]
            cipher_bytes,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="密码格式无效") from exc
    try:
        plain = plain_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=422, detail="密码格式无效") from exc
    if not _plain_password_length_ok(plain):
        raise HTTPException(status_code=422, detail="密码格式无效")
    # 拒绝控制字符，避免异常字节进入 bcrypt。
    if any(ord(ch) < 32 for ch in plain):
        raise HTTPException(status_code=422, detail="密码格式无效")
    return plain


def _plain_password_length_ok(plain: str) -> bool:
    """明文长度按 Unicode 码点计，必须落在约定的最短和最长之间。"""
    return PLAIN_PASSWORD_MIN <= len(plain) <= PLAIN_PASSWORD_MAX


def hash_password(plain: str) -> str:
    """注册或改密时写入 users.password_hash。"""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, password_hash: str) -> bool:
    """登录时比对明文与库中 bcrypt 哈希。"""
    return bcrypt.checkpw(plain.encode("utf-8"), password_hash.encode("utf-8"))


def create_access_token(user_id: int) -> str:
    """签发访问令牌；sub 为用户主键 id 的字符串形式。"""
    expire = datetime.now(timezone.utc) + timedelta(minutes=JWT_ACCESS_EXPIRE_MINUTES)
    payload = {"sub": str(user_id), "exp": expire, "typ": JWT_TYP_ACCESS}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def create_refresh_token(user_id: int) -> str:
    """签发刷新令牌。载荷只有用户编号、过期时间和刷新类型，不含角色或口令。"""
    expire = datetime.now(timezone.utc) + timedelta(days=JWT_REFRESH_EXPIRE_DAYS)
    payload = {"sub": str(user_id), "exp": expire, "typ": JWT_TYP_REFRESH}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _decode_token(token: str, *, expected_typ: str, expired_message: str) -> int:
    """校验签名、过期时间和令牌类型，返回用户编号。过期使用调用方文案，其余失败统一未授权。"""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        # 过期与签名错误分开：刷新令牌过期要提示重新登录，访问令牌仍用未授权。
        raise HTTPException(status_code=401, detail=expired_message) from exc
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="未授权") from exc
    # 刷新令牌不能当访问令牌用，访问令牌也不能拿去换新令牌。
    if payload.get("typ") != expected_typ:
        raise HTTPException(status_code=401, detail="未授权")
    sub = payload.get("sub")
    if sub is None:
        raise HTTPException(status_code=401, detail="未授权")
    return int(sub)


def decode_access_token(token: str) -> int:
    """校验签名与过期，返回用户 id；失败统一 401。"""
    return _decode_token(token, expected_typ=JWT_TYP_ACCESS, expired_message="未授权")


def decode_refresh_token(token: str) -> int:
    """校验刷新令牌并返回用户编号。过期时提示登录已过期，不接受访问令牌。"""
    return _decode_token(token, expected_typ=JWT_TYP_REFRESH, expired_message="登录已过期")


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    """FastAPI 依赖：解析 Bearer JWT，加载未删除的用户。

    挂载在 main.py 业务 router 的 dependencies 上；无会话表，不校验服务端吊销。
    这里只证明「已登录」。权限码由 core.permissions.enforce_route_permission 再校验。
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        # 没有携带访问令牌，或方案不是 Bearer，都按未登录处理。
        raise HTTPException(status_code=401, detail="未授权")
    user_id = decode_access_token(credentials.credentials)
    user = (
        await db.scalars(select(User).where(User.id == user_id, User.is_deleted == 1))
    ).first()
    if user is None:
        # 用户不存在或已删除都返回未授权，不向调用方区分这两种情况。
        raise HTTPException(status_code=401, detail="未授权")
    return user


def init_security() -> None:
    """database.init_db() 启动时调用，预热 RSA，避免首个登录请求才生成密钥。"""
    validate_production_settings()
    _load_rsa_keys()
