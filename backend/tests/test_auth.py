"""登录、令牌校验、续期、身份重读（API 1.4、2.1，NFR-11）。"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import get_settings
from app.core.security.security import create_access_token, decode_access_token
from tests.conftest import TEST_PASSWORD, login

pytestmark = pytest.mark.db

PROTECTED = "/api/admin/permissions"  # 只给管理员，用来区分 401 与 403


def _token_for(user, **kw) -> str:
    return create_access_token(
        user_id=user.id,
        username=user.username,
        user_type=user.user_type,
        employee_role=user.employee_role,
        customer_level=user.customer_level,
        **kw,
    )


async def test_login_success_returns_token_and_masked_display_name(client, world):
    resp = await client.post("/api/auth/login", json={"username": "t_cust1", "password": TEST_PASSWORD})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["token_type"] == "Bearer" and data["expires_in"] == 86400
    assert data["user"] == {
        "id": world.users["cust1"].id,
        "username": "t_cust1",
        "user_type": "CUSTOMER",
        "role": "客户",
        "display_name": "张*",
        "real_name": "张三",
    }
    claims = jwt.decode(data["access_token"], options={"verify_signature": False})
    assert set(claims) == {"user_id", "username", "user_type", "customer_level", "exp"}
    assert claims["exp"] - datetime.now(UTC).timestamp() == pytest.approx(24 * 3600, abs=60)


async def test_employee_token_payload_has_employee_role(client, world):
    token = await login(client, "t_advisor1")
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["employee_role"] == "理财顾问" and "customer_level" not in claims


@pytest.mark.parametrize(
    ("username", "password"),
    [("t_cust1", "wrong-pass"), ("no_such_user", TEST_PASSWORD), ("t_disabled", TEST_PASSWORD)],
)
async def test_login_failures_share_one_message(client, world, username, password):
    resp = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 401
    assert resp.json()["code"] == 401 and resp.json()["message"] == "用户名或密码错误"


@pytest.mark.parametrize(
    ("username", "expected_real_name", "expected_masked"),
    [
        ("t_cust1", "张三", "张*"),  # 客户
        ("t_advisor1", "测试员工", "测***"),  # 员工
    ],
)
async def test_login_returns_full_real_name_and_masked_display_name(
    client, world, username, expected_real_name, expected_masked
):
    """OQ-44：登录响应 user.real_name 是本人全名，display_name 仍是掩码值。"""
    resp = await client.post("/api/auth/login", json={"username": username, "password": TEST_PASSWORD})
    assert resp.status_code == 200
    user = resp.json()["data"]["user"]
    assert user["real_name"] == expected_real_name
    assert user["display_name"] == expected_masked
    assert user["real_name"] != user["display_name"]


@pytest.mark.parametrize(
    ("username", "password"),
    [("t_cust1", "wrong-pass"), ("no_such_user", TEST_PASSWORD), ("t_disabled", TEST_PASSWORD)],
)
async def test_login_failure_response_has_no_real_name(client, world, username, password):
    resp = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 401
    assert "real_name" not in resp.text


async def test_login_validation_is_400(client):
    resp = await client.post("/api/auth/login", json={"username": "", "password": "x" * 100})
    assert resp.status_code == 400


async def test_all_five_roles_can_login(client, world):
    for key in ("cust1", "advisor1", "manager1", "risk", "admin"):
        await login(client, f"t_{key}")


async def test_missing_token_is_401(client, world):
    resp = await client.get(PROTECTED)
    assert resp.status_code == 401 and resp.json()["code"] == 401


async def test_expired_token_is_401(client, world):
    token = _token_for(world.users["admin"], now=datetime.now(UTC) - timedelta(hours=25))
    resp = await client.get(PROTECTED, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


async def test_tampered_token_is_401(client, world):
    token = await login(client, "t_cust1")
    header, payload, sig = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["user_id"] = world.users["admin"].id  # 冒充管理员
    forged_payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    for bad in (f"{header}.{forged_payload}.{sig}", token[:-2] + ("AA" if token[-2:] != "AA" else "BB")):
        resp = await client.get(PROTECTED, headers={"Authorization": f"Bearer {bad}"})
        assert resp.status_code == 401


async def test_wrong_secret_and_alg_none_are_401(client, world):
    admin = world.users["admin"]
    payload = {"user_id": admin.id, "username": admin.username, "user_type": "EMPLOYEE",
               "employee_role": "管理员", "exp": datetime.now(UTC) + timedelta(hours=1)}
    other = jwt.encode(payload, "x" * 40, algorithm="HS256")
    none = jwt.encode(payload, None, algorithm="none")
    for bad in (other, none, "not-a-jwt"):
        resp = await client.get(PROTECTED, headers={"Authorization": f"Bearer {bad}"})
        assert resp.status_code == 401


async def test_token_for_nonexistent_user_is_401(client, world):
    payload = {"user_id": 2**62, "username": "ghost", "user_type": "EMPLOYEE", "employee_role": "管理员",
               "exp": datetime.now(UTC) + timedelta(hours=1)}
    token = jwt.encode(payload, get_settings().require_jwt_secret(), algorithm="HS256")
    resp = await client.get(PROTECTED, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


async def test_disabled_after_login_fails_immediately(client, world, db_session):
    token = await login(client, "t_admin")
    ok = await client.get(PROTECTED, headers={"Authorization": f"Bearer {token}"})
    assert ok.status_code == 200
    world.users["admin"].status = "禁用"
    await db_session.flush()
    resp = await client.get(PROTECTED, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


async def test_customer_calling_employee_endpoint_is_403(client, world):
    token = await login(client, "t_cust1")
    resp = await client.get(PROTECTED, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403 and resp.json()["code"] == 403


async def test_renewal_header_when_less_than_12h_left(client, world, redis_clean):
    admin = world.users["admin"]
    # 剩余 11 小时：应续期
    near = _token_for(admin, now=datetime.now(UTC) - timedelta(hours=13))
    resp = await client.get(PROTECTED, headers={"Authorization": f"Bearer {near}"})
    assert resp.status_code == 200
    renewed = resp.headers.get("X-Renewed-Token")
    assert renewed and renewed != near
    claims = decode_access_token(renewed)
    assert claims.user_id == admin.id
    assert claims.exp - datetime.now(UTC) > timedelta(hours=23)

    # 剩余 23 小时：不续期
    fresh = _token_for(admin, now=datetime.now(UTC) - timedelta(hours=1))
    resp = await client.get(PROTECTED, headers={"Authorization": f"Bearer {fresh}"})
    assert resp.status_code == 200 and "X-Renewed-Token" not in resp.headers


async def test_login_records_last_login_time(client, world):
    assert world.users["cust2"].last_login_time is None
    await login(client, "t_cust2")
    assert world.users["cust2"].last_login_time is not None
