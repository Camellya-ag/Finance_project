# 导入用途说明
# os：读取是否只在 HTTPS 下发送 Cookie 的开关。
# fastapi.Response：在响应上写入或清除刷新令牌 Cookie。

"""103101：refresh_token HttpOnly Cookie 读写。"""

import os

from fastapi import Response

# 刷新令牌 Cookie 的名称。登录写入和退出删除必须使用同一个名称。
REFRESH_COOKIE_NAME = "refresh_token"
# 只挂在认证路径下，避免浏览器把该 Cookie 带到其他接口。写入和删除的路径必须一致。
REFRESH_COOKIE_PATH = "/api/v1/auth"


def _cookie_secure() -> bool:
    """为真时 Cookie 只在 HTTPS 连接上发送。本地 HTTP 默认关闭，由环境变量决定。"""
    return os.getenv("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")


def refresh_cookie_max_age_seconds(refresh_expire_days: int) -> int:
    """把刷新令牌的有效天数换成 Cookie 存活秒数，天数与令牌有效期使用同一配置。"""
    return refresh_expire_days * 86400


def set_refresh_cookie(response: Response, token: str, *, max_age: int) -> None:
    """把刷新令牌写入 Cookie。HttpOnly，脚本读不到；路径只覆盖认证接口。"""
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=token,
        httponly=True,
        path=REFRESH_COOKIE_PATH,
        max_age=max_age,
        samesite="lax",
        secure=_cookie_secure(),
    )


def clear_refresh_cookie(response: Response) -> None:
    """按写入时的同一路径删除刷新令牌 Cookie。路径不一致时浏览器不会清掉。"""
    response.delete_cookie(key=REFRESH_COOKIE_NAME, path=REFRESH_COOKIE_PATH)
