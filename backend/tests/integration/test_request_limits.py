"""验证上传请求大小限制、认证限流及对其他路由的影响。"""
import unittest
import asyncio

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from app.core.middleware.request_limits import AuthRateLimit, UploadBodyLimit


class RequestLimitTests(unittest.TestCase):
    def test_upload_body_over_limit_returns_413(self):
        app = FastAPI()
        app.add_middleware(UploadBodyLimit, max_bytes=10)

        @app.post('/api/v1/files')
        async def upload(request: Request):
            return {'size': len(await request.body())}

        with TestClient(app) as client:
            self.assertEqual(client.post('/api/v1/files', content=b'1234567890').status_code, 200)
            response = client.post('/api/v1/files', content=b'12345678901')
            self.assertEqual(response.status_code, 413)
            self.assertEqual(response.json()['code'], 413)

    def test_other_routes_are_unaffected(self):
        app = FastAPI()
        app.add_middleware(UploadBodyLimit, max_bytes=1)

        @app.post('/other')
        async def other(request: Request):
            return {'size': len(await request.body())}

        with TestClient(app) as client:
            self.assertEqual(client.post('/other', content=b'ab').json(), {'size': 2})

    def test_chunked_upload_is_limited_without_content_length(self):
        # 模拟没有 Content-Length 的分块请求，确保按实际字节数拒绝。
        called = False
        sent = []
        messages = iter([
            {'type': 'http.request', 'body': b'123456', 'more_body': True},
            {'type': 'http.request', 'body': b'78901', 'more_body': False},
        ])

        async def receive():
            return next(messages)

        async def send(message):
            sent.append(message)

        async def app(scope, receive, send):
            nonlocal called
            called = True

        scope = {'type': 'http', 'method': 'POST', 'path': '/api/v1/files', 'headers': []}
        asyncio.run(UploadBodyLimit(app, max_bytes=10)(scope, receive, send))
        self.assertFalse(called)
        self.assertEqual(sent[0]['status'], 413)

    def test_auth_rate_limit_and_window_expiry(self):
        # 固定单调时钟验证窗口内拒绝及窗口过期后恢复。
        from unittest.mock import patch
        app = FastAPI()
        app.add_middleware(AuthRateLimit, limit=2, window=60)

        @app.post('/api/v1/auth/login')
        async def login():
            return {'ok': True}

        with TestClient(app) as client:
            with patch('app.core.middleware.request_limits.time.monotonic', return_value=100):
                self.assertEqual(client.post('/api/v1/auth/login').status_code, 200)
                self.assertEqual(client.post('/api/v1/auth/login').status_code, 200)
                response = client.post('/api/v1/auth/login')
                self.assertEqual(response.status_code, 429)
                self.assertEqual(response.headers['retry-after'], '60')
            with patch('app.core.middleware.request_limits.time.monotonic', return_value=161):
                self.assertEqual(client.post('/api/v1/auth/login').status_code, 200)


if __name__ == '__main__':
    unittest.main()
