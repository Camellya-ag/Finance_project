"""在 ASGI 入口限制认证请求频率和上传请求体大小。"""
import os
import tempfile
import threading
import time
import math
from collections import deque

from starlette.responses import JSONResponse


class AuthRateLimit:
    """按直接连接地址限制登录和注册；各进程独立计数，多实例需由代理统一限流。"""
    def __init__(self, app, limit: int | None = None, window: int | None = None):
        self.app = app
        self.limit = limit if limit is not None else int(os.getenv('AUTH_RATE_LIMIT', '10'))
        self.window = window if window is not None else int(os.getenv('AUTH_RATE_WINDOW_SECONDS', '60'))
        if self.limit <= 0 or self.window <= 0:
            raise ValueError('authentication rate limits must be positive')
        # 每个地址保存滑动窗口内的请求时间；锁保护同一进程内的并发访问。
        self.entries = {}
        self.lock = threading.Lock()

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] != 'POST' or scope['path'].rstrip('/') not in ('/api/v1/auth/login', '/api/v1/auth/register'):
            await self.app(scope, receive, send)
            return
        # 单调时钟不受系统时间调整影响；不读取客户端可伪造的转发头。
        now = time.monotonic()
        key = (scope.get('client') or ('unknown', 0))[0]
        retry = 0
        with self.lock:
            # 达到地址数上限时先清理过期记录，仍满则拒绝新地址，避免内存无限增长。
            if len(self.entries) >= 10000 and key not in self.entries:
                self.entries = {k: v for k, v in self.entries.items() if v and v[-1] > now - self.window}
                if len(self.entries) >= 10000:
                    retry = self.window
            if not retry:
                calls = self.entries.setdefault(key, deque())
                # 移除窗口外的请求；命中上限时返回剩余等待秒数。
                while calls and calls[0] <= now - self.window:
                    calls.popleft()
                if len(calls) >= self.limit:
                    retry = max(1, math.ceil(calls[0] + self.window - now))
                else:
                    calls.append(now)
        if retry:
            await JSONResponse({'code': 429, 'message': '请求过于频繁，请稍后重试', 'data': None}, status_code=429, headers={'Retry-After': str(retry)})(scope, receive, send)
            return
        await self.app(scope, receive, send)


class UploadBodyLimit:
    """在 multipart 解析前限制整个请求体，文件内容上限仍由上传服务单独校验。"""

    def __init__(self, app, max_bytes: int | None = None):
        self.app = app
        # 默认比文件大小上限多 1 MiB，留给 multipart 边界和表单字段。
        self.max_bytes = max_bytes if max_bytes is not None else int(
            os.getenv('UPLOAD_MAX_REQUEST_BYTES', str(int(os.getenv('UPLOAD_MAX_BYTES', str(10 * 1024 * 1024))) + 1024 * 1024))
        )
        if self.max_bytes <= 0:
            raise ValueError('UPLOAD_MAX_REQUEST_BYTES must be positive')

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] != 'POST' or scope['path'].rstrip('/') != '/api/v1/files':
            await self.app(scope, receive, send)
            return

        async def reject():
            await JSONResponse({'code': 413, 'message': '请求大小超过限制', 'data': None}, status_code=413)(scope, receive, send)

        # Content-Length 可提前拒绝；缺失或无效时仍靠实际读取的字节数检查。
        headers = dict(scope.get('headers', []))
        try:
            length = int(headers.get(b'content-length', b'0'))
        except ValueError:
            length = 0
        if length > self.max_bytes:
            await reject()
            return
        # 小请求暂存在内存，超过 1 MiB 自动转到临时文件；退出时自动清理。
        with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as body:
            size = 0
            while True:
                message = await receive()
                if message['type'] == 'http.disconnect':
                    return
                chunk = message.get('body', b'')
                size += len(chunk)
                if size > self.max_bytes:
                    await reject()
                    return
                body.write(chunk)
                if not message.get('more_body', False):
                    break
            body.seek(0)
            remaining = size
            empty_sent = False

            # 校验通过后分块重放给下游，使 FastAPI 仍能正常解析原始请求。
            async def replay():
                nonlocal remaining, empty_sent
                if remaining:
                    chunk = body.read(min(1024 * 1024, remaining))
                    remaining -= len(chunk)
                    empty_sent = True
                    return {'type': 'http.request', 'body': chunk, 'more_body': remaining > 0}
                # 空请求也要先返回一个完整的 http.request 消息。
                if not empty_sent:
                    empty_sent = True
                    return {'type': 'http.request', 'body': b'', 'more_body': False}
                return await receive()

            await self.app(scope, replay, send)
