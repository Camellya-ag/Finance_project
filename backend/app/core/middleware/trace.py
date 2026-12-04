"""trace_id、访问日志与未捕获异常兜底（纯 ASGI 中间件，挂在最外层）。

- 每个请求由服务端生成 trace_id，写入 ContextVar 和响应头 X-Trace-Id；请求头里的
  X-Request-ID 一律忽略（API 1.2）。
- 所有响应带 X-Content-Type-Options: nosniff（API 七）。
- 访问日志只记方法、路径（不含查询串）、状态码、耗时（架构 4.10）。Uvicorn 自带访问日志要关掉，
  启动参数用 --no-access-log，另见 logging_config 里对 uvicorn.access 的处理。
- 未捕获异常：记录堆栈（日志经脱敏），返回 500 统一信封，不暴露内部信息。
"""

from __future__ import annotations

import json
import logging
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.middleware.request_context import new_trace_id, reset_trace_id, set_trace_id
from app.core.responses.responses import error_body

access_logger = logging.getLogger("app.access")
error_logger = logging.getLogger("app.exceptions")


class TraceIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        trace_id = new_trace_id()
        token = set_trace_id(trace_id)
        started = False
        status = 500
        t0 = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal started, status
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in (b"x-trace-id", b"x-content-type-options")
                ]
                headers.append((b"x-trace-id", trace_id.encode()))
                headers.append((b"x-content-type-options", b"nosniff"))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            error_logger.exception("未处理异常 %s %s", scope.get("method"), scope.get("path"))
            if not started:
                body = json.dumps(error_body(500, "服务内部错误"), ensure_ascii=False).encode("utf-8")
                await send_wrapper(
                    {
                        "type": "http.response.start",
                        "status": 500,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send_wrapper({"type": "http.response.body", "body": body})
        finally:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            # 只记 path，不记 query_string
            access_logger.info("%s %s %s %.1fms", scope.get("method"), scope.get("path"), status, elapsed_ms)
            reset_trace_id(token)
