# 导入用途说明
# logging：记录登录失败。
# fastapi.APIRouter、Cookie、Depends、HTTPException、Response：注册路由、读取刷新 Cookie、注入 Service、抛出 401、写响应头。
# core.cookie_auth 的刷新 Cookie 名称、清除、有效秒数和写入：只处理 Cookie，不访问数据库。
# core.responses.ok：组装统一成功响应。
# core.security 的有效期、签发与解析令牌、解密密码、导出公钥：认证材料的生成和读取。
# scheme.auth.AuthCredentials、PublicKeyResponse、TokenResponse：登录注册请求体，以及公钥和令牌响应。
# service.auth_service.AuthService、auth_service：校验和注册用户；数据库会话由该依赖取得。

"""认证：公钥、登录、注册、刷新、登出。"""

import logging

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response

from app.core.security.cookie_auth import (
    REFRESH_COOKIE_NAME,
    clear_refresh_cookie,
    refresh_cookie_max_age_seconds,
    set_refresh_cookie,
)
from app.core.responses.responses import ok
from app.core.security.security import (
    JWT_REFRESH_EXPIRE_DAYS,
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    decrypt_password_cipher,
    get_public_key_pem,
)
from app.modules.auth.schemas import AuthCredentials, PublicKeyResponse, TokenResponse
from app.modules.auth.service import AuthService, auth_service

logger = logging.getLogger(__name__)

# 下面的公钥和登出保持同步；登录、注册、刷新要 await。
# 不导入 DAO，不直接 Depends(get_db)。
router = APIRouter(prefix="/auth", tags=["认证"])

# 刷新 Cookie 的存活时间跟刷新令牌有效期对齐；具体秒数不写在注释里。
_REFRESH_MAX_AGE = refresh_cookie_max_age_seconds(JWT_REFRESH_EXPIRE_DAYS)


# 公钥、签发令牌、写入刷新 Cookie 和登出都不访问数据库，保持同步函数。
# 登录、注册、刷新要确认用户，因此是 async def，并 await AuthService。
# 密码密文在本接口解密，用户名和密码是否匹配由 AuthService 校验。
async def _load_active_user(auth: AuthService, user_id: int):
    """按主键加载仍有效的用户。刷新接口会 await 本函数。

    用户不存在时抛出 401。不自行抛出 404/500。
    """
    user = await auth.get_active_user(user_id)
    # 用户已失效时，由本函数翻成 401。
    if user is None:
        raise HTTPException(status_code=401, detail="未授权")
    return user


def _issue_auth_response(response: Response, user_id: int, *, message: str, code: int = 200):
    """签发访问令牌，并把刷新令牌写入 Cookie。不访问数据库，保持同步。

    成功状态码由 code 决定：登录为 200，注册为 201。不自行抛出 404/500。
    """
    access = create_access_token(user_id)
    refresh = create_refresh_token(user_id)
    set_refresh_cookie(response, refresh, max_age=_REFRESH_MAX_AGE)
    return ok(TokenResponse(access_token=access), code=code, message=message)


@router.get("/public-key", summary="获取 RSA 公钥")
def auth_public_key():
    """返回 RSA 公钥，供前端加密密码。不访问数据库，保持同步。

    成功状态码 200。本接口不自行抛出 404/500。
    """
    return ok(PublicKeyResponse(public_key=get_public_key_pem()))


@router.post("/login", summary="登录")
async def auth_login(body: AuthCredentials, response: Response, auth: AuthService = Depends(auth_service)):
    """解密密码后交给 AuthService 校验，通过后签发令牌。

    成功状态码 200。用户名或密码错误时本接口抛出 401。本接口不自行抛出 404/500。
    """
    # 密文在接口层解密，校验交给 AuthService。
    plain = decrypt_password_cipher(body.password)
    user = await auth.authenticate(body.username, plain)
    # 校验失败由本接口翻成 401。
    if user is None:
        logger.info("登录失败 username=%s", body.username)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    return _issue_auth_response(response, user.id, message="登录成功")


@router.post("/register", summary="注册", status_code=201)
async def auth_register(body: AuthCredentials, response: Response, auth: AuthService = Depends(auth_service)):
    """解密密码后交给 AuthService 注册，并签发令牌。

    成功状态码 201。本接口不自行抛出 404/500；用户名已存在时由 AuthService 抛出。
    """
    # 同样先在接口层解密，再 await AuthService.register。
    plain = decrypt_password_cipher(body.password)
    user = await auth.register(body.username, plain)
    return _issue_auth_response(response, user.id, code=201, message="注册成功")


@router.post("/refresh", summary="刷新 access_token")
async def auth_refresh(
    response: Response,
    auth: AuthService = Depends(auth_service),
    refresh_token: str | None = Cookie(None, alias=REFRESH_COOKIE_NAME),
):
    """凭刷新 Cookie 确认用户仍有效，并签发新的访问令牌。

    成功状态码 200。缺少刷新 Cookie，或用户已不可用时，本接口抛出 401。本接口不自行抛出 404/500。
    """
    # 没有刷新 Cookie 时由本接口返回 401，此时还不访问数据库。
    if not refresh_token:
        raise HTTPException(status_code=401, detail="登录已过期")
    user_id = decode_refresh_token(refresh_token)
    # 解析令牌后 await AuthService，确认用户仍然有效。
    await _load_active_user(auth, user_id)
    access = create_access_token(user_id)
    return ok(TokenResponse(access_token=access))


@router.post("/logout", summary="登出")
def auth_logout(response: Response):
    """清除刷新 Cookie，结束登录态。不访问数据库，保持同步。

    成功状态码 200。本接口不自行抛出 404/500。
    """
    # 只清理 Cookie，不查询或修改数据库。
    clear_refresh_cookie(response)
    return ok(message="ok")
