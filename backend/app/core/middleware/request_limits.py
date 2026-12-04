"""登录限流（拷自基项目 request_limits.py 后修改，API 七、基项目差异清单 Q6）。

- 只限 POST /api/auth/login，按直接连接的地址计数（不读可伪造的转发头）。
- 默认 60 秒 30 次，超出返回 HTTP 429。阈值与开关来自 .env：
  LOGIN_RATE_LIMIT_ENABLED、LOGIN_RATE_LIMIT、LOGIN_RATE_WINDOW_SECONDS。
- 计数在进程内（Uvicorn 单 worker，D-04），重启清零。
- 基项目的上传体积限制（UploadBodyLimit）D2 做知识上传时再按需拷入。
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections import deque

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.responses.responses import error_body

LOGIN_PATH = "/api/auth/login"
_MAX_TRACKED_ADDRESSES = 10000


class LoginRateLimit:
    def __init__(self, app: ASGIApp, *, limit: int, window: int, enabled: bool = True) -> None:
        if limit <= 0 or window <= 0:
            raise ValueError("登录限流的次数和窗口必须为正数")
        self.app = app
        self.limit = limit
        self.window = window
        self.enabled = enabled
        self._entries: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _check(self, key: str) -> int:
        """返回需要等待的秒数；0 表示放行并已计数。"""
        now = time.monotonic()
        with self._lock:
            if len(self._entries) >= _MAX_TRACKED_ADDRESSES and key not in self._entries:
                self._entries = {k: v for k, v in self._entries.items() if v and v[-1] > now - self.window}
                if len(self._entries) >= _MAX_TRACKED_ADDRESSES:
                    return self.window
            calls = self._entries.setdefault(key, deque())
            while calls and calls[0] <= now - self.window:
                calls.popleft()
            if len(calls) >= self.limit:
                return max(1, math.ceil(calls[0] + self.window - now))
            calls.append(now)
            return 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            not self.enabled
            or scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"].rstrip("/") != LOGIN_PATH
        ):
            await self.app(scope, receive, send)
            return
        key = (scope.get("client") or ("unknown", 0))[0]
        retry = self._check(key)
        if retry:
            body = json.dumps(error_body(429, "请求过于频繁，请稍后重试"), ensure_ascii=False).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 429,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                        (b"retry-after", str(retry).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
