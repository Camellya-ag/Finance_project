"""统一响应与全局异常（API 1.2、1.3）：信封结构、HTTP 状态码、trace_id。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, Field

from app.core.exceptions import BizCode, BusinessError, ForbiddenError, NotFoundError, UnauthorizedError
from app.core.responses.responses import ApiResponse, ok
from app.main import create_app


class _Body(BaseModel):
    amount: int = Field(gt=0)
    password: str


@pytest.fixture
async def app_client():
    app = create_app()

    @app.get("/api/_t/ok")
    async def _ok() -> ApiResponse[dict]:
        return ok({"x": 1})

    @app.post("/api/_t/validate")
    async def _validate(body: _Body) -> ApiResponse[dict]:
        return ok({})

    @app.get("/api/_t/401")
    async def _401():
        raise UnauthorizedError()

    @app.get("/api/_t/403")
    async def _403():
        raise ForbiddenError()

    @app.get("/api/_t/404")
    async def _404():
        raise NotFoundError("客户不存在")

    @app.get("/api/_t/1005")
    async def _1005():
        raise BusinessError(BizCode.SUITABILITY_MISMATCH, "适当性不匹配", data={"reason_code": "LEVEL_EXCEEDED"})

    @app.get("/api/_t/500")
    async def _500():
        raise RuntimeError("SELECT secret FROM sys_user -- internal detail 13812345678")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _assert_envelope(resp, code: int, http: int):
    assert resp.status_code == http
    body = resp.json()
    assert set(body) == {"code", "message", "data", "trace_id"}
    assert body["code"] == code
    assert body["trace_id"] and resp.headers["X-Trace-Id"] == body["trace_id"]
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    return body


async def test_success_envelope(app_client):
    body = _assert_envelope(await app_client.get("/api/_t/ok"), 200, 200)
    assert body["message"] == "success" and body["data"] == {"x": 1}


async def test_validation_error_is_400_with_field_errors_and_no_input_echo(app_client):
    resp = await app_client.post("/api/_t/validate", json={"amount": -1, "password": "TopSecret!"})
    body = _assert_envelope(resp, 400, 400)
    assert body["message"] == "参数错误"
    assert {e["field"] for e in body["data"]["errors"]} == {"amount"}
    assert "TopSecret" not in resp.text and "-1" not in resp.text


async def test_malformed_json_is_400(app_client):
    resp = await app_client.post(
        "/api/_t/validate", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    _assert_envelope(resp, 400, 400)


@pytest.mark.parametrize(("path", "code"), [("/api/_t/401", 401), ("/api/_t/403", 403), ("/api/_t/404", 404)])
async def test_protocol_errors(app_client, path, code):
    _assert_envelope(await app_client.get(path), code, code)


async def test_401_has_www_authenticate(app_client):
    resp = await app_client.get("/api/_t/401")
    assert resp.headers.get("WWW-Authenticate") == "Bearer"


async def test_unknown_route_is_404_envelope(app_client):
    _assert_envelope(await app_client.get("/api/no-such-route"), 404, 404)


async def test_business_code_returns_http_200(app_client):
    body = _assert_envelope(await app_client.get("/api/_t/1005"), 1005, 200)
    assert body["data"] == {"reason_code": "LEVEL_EXCEEDED"}


async def test_unhandled_exception_is_500_without_details(app_client):
    resp = await app_client.get("/api/_t/500")
    body = _assert_envelope(resp, 500, 500)
    assert body["message"] == "服务内部错误"
    assert "SELECT" not in resp.text and "Traceback" not in resp.text and "13812345678" not in resp.text


async def test_trace_id_is_server_generated_and_ignores_client_request_id(app_client):
    r1 = await app_client.get("/api/_t/ok", headers={"X-Request-ID": "forged-id", "X-Trace-Id": "forged-too"})
    r2 = await app_client.get("/api/_t/ok")
    t1 = r1.json()["trace_id"]
    assert t1 not in ("forged-id", "forged-too")
    assert r1.headers["X-Trace-Id"] == t1
    assert t1 != r2.json()["trace_id"]


def test_business_error_rejects_codes_outside_range():
    with pytest.raises(ValueError):
        BusinessError(400, "x")


async def test_docs_both_paths_served(app_client):
    for path in ("/docs", "/api/docs"):
        resp = await app_client.get(path)
        assert resp.status_code == 200 and "swagger" in resp.text.lower()
    assert (await app_client.get("/openapi.json")).status_code == 200
