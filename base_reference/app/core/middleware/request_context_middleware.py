# 导入用途说明
# fastapi.FastAPI、Request：注册中间件并读取请求头。
# starlette.middleware.base.BaseHTTPMiddleware：在整次请求生命周期内绑定 request_id。
# core.request_context：解析/生成 id 与 ContextVar。

"""为每个 HTTP 请求绑定 request_id，并在响应头回传 X-Request-ID。"""

from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.middleware.request_context import request_id_var, resolve_request_id

_RESPONSE_HEADER = "X-Request-ID"


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = resolve_request_id(request.headers.get("x-request-id"))
        token = request_id_var.set(request_id)
        try:
            response = await call_next(request)
            response.headers[_RESPONSE_HEADER] = request_id
            return response
        finally:
            request_id_var.reset(token)


def register_request_context_middleware(app: FastAPI) -> None:
    """挂到应用最外层（main.py 里应最后 add_middleware），保证下游日志都有 request_id。"""
    app.add_middleware(RequestContextMiddleware)
