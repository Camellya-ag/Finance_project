"""全局异常 → 统一信封（API 1.3）。

- 参数校验失败：HTTP 400 / code 400，data.errors 给出字段和原因，不回显输入值。
- AppError：按异常自带的 http_status 和 code；业务码 1001–1005 为 HTTP 200。
- 框架的 HTTPException（如路由不存在 404、方法不允许 405）：code 与状态码相同。
- 未捕获异常：由 TraceIdMiddleware 兜底为 500（见 middleware/trace.py），因为 Starlette 把
  Exception 处理器挂在最外层，那里已经拿不到响应头里的 X-Trace-Id。
不返回异常堆栈、SQL 原文、框架默认错误页（FR-003）。
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.exceptions.errors import AppError, UnauthorizedError
from app.core.responses.responses import error_body

logger = logging.getLogger("app.exceptions")

_HTTP_MESSAGES = {
    400: "参数错误",
    401: "未认证",
    403: "不允许执行该操作",
    404: "资源不存在",
    405: "请求方法不允许",
    413: "请求大小超过限制",
    429: "请求过于频繁，请稍后重试",
}


def _field(loc: tuple) -> str:
    parts = [str(p) for p in loc if p not in ("body", "query", "path", "header")]
    return ".".join(parts) or "body"


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        level = logging.WARNING if exc.http_status in (401, 403) else logging.INFO
        logger.log(level, "%s %s -> code=%s %s", request.method, request.url.path, exc.code, exc.message)
        headers = {"WWW-Authenticate": "Bearer"} if isinstance(exc, UnauthorizedError) else None
        return JSONResponse(
            status_code=exc.http_status, content=error_body(exc.code, exc.message, exc.data), headers=headers
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        errors = [{"field": _field(tuple(e.get("loc", ()))), "msg": e.get("msg", "")} for e in exc.errors()]
        logger.info("%s %s -> 参数错误 %s", request.method, request.url.path, [e["field"] for e in errors])
        return JSONResponse(status_code=400, content=error_body(400, "参数错误", {"errors": errors}))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        message = _HTTP_MESSAGES.get(exc.status_code, "请求失败")
        if exc.status_code >= 500:
            logger.error("%s %s -> HTTP %s", request.method, request.url.path, exc.status_code)
        else:
            logger.info("%s %s -> HTTP %s", request.method, request.url.path, exc.status_code)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(exc.status_code, message),
            headers=getattr(exc, "headers", None),
        )
