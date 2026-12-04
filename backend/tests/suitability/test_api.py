"""POST /api/risk/suitability-check（API 2.5、1.3、第三节权限）。所有写入都在回滚的事务里。"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app.model.entities import FinCustomerProfile
from app.model.enums import CUSTOMER_RISK_NAMES
from app.service import suitability as suit_mod
from app.service.suitability import today_bj
from tests.conftest import login
from tests.suitability.conftest import years_ago

pytestmark = pytest.mark.db

URL = "/api/risk/suitability-check"
RESULT_KEYS = {"is_suitable", "risk_level_match", "need_disclosure", "reason_code", "rule_version"}


async def _set_profile(db, world, key: str, level: str | None = "C3", **fields):
    """把 world 里某个客户的画像改成可判定的状态（等级、有效期、年龄、收入资产）。"""
    user = world.users[key]
    user.birth_date = fields.pop("birth", years_ago(40))
    prof = (await db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == user.id))).one()
    prof.risk_level = CUSTOMER_RISK_NAMES[level] if level else None
    prof.risk_level_code = level
    prof.assessment_valid_until = fields.pop("valid_until", today_bj() + timedelta(days=200))
    prof.annual_income = fields.pop("income", Decimal("120000"))
    prof.total_assets = fields.pop("assets", Decimal("800000"))
    await db.flush()
    return user


@pytest.fixture
async def ready(world, db_session, redis_clean):
    await _set_profile(db_session, world, "cust1", "C3")
    await _set_profile(db_session, world, "cust2", "C3")
    return world


@pytest.fixture
async def headers(client, ready):
    cache: dict[str, dict[str, str]] = {}

    async def get(key: str) -> dict[str, str]:
        if key not in cache:
            cache[key] = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
        return cache[key]

    return get


async def _post(client, h, customer_id, product_id):
    return await client.post(URL, json={"customer_id": customer_id, "product_id": product_id}, headers=h)


# ---------------------------------------------------------------- 结果与状态码
async def test_pass_returns_200_with_full_result(client, ready, headers, factory):
    p = await factory.product("R3")
    resp = await _post(client, await headers("advisor1"), ready.users["cust1"].id, p.id)
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 200
    assert set(body["data"]) == RESULT_KEYS
    assert body["data"] == {
        "is_suitable": True,
        "risk_level_match": {"customer_level": "C3", "max_allowed": "R3", "product_level": "R3"},
        "need_disclosure": False,
        "reason_code": None,
        "rule_version": "v1-requirement",
    }


async def test_mismatch_returns_1005_with_full_result(client, ready, headers, factory):
    p = await factory.product("R4")
    resp = await _post(client, await headers("advisor1"), ready.users["cust1"].id, p.id)
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 1005
    assert body["message"]
    assert body["data"] == {
        "is_suitable": False,
        "risk_level_match": {"customer_level": "C3", "max_allowed": "R3", "product_level": "R4"},
        "need_disclosure": False,
        "reason_code": "LEVEL_EXCEEDED",
        "rule_version": "v1-requirement",
    }


@pytest.mark.parametrize(
    ("level", "product", "ok"),
    [
        ("C1", "R1", True), ("C1", "R2", False),
        ("C2", "R2", True), ("C2", "R3", False),
        ("C3", "R3", True), ("C3", "R4", False),
        ("C4", "R4", True), ("C4", "R5", False),
        ("C5", "R5", True),
    ],
)
async def test_matrix_boundaries_via_api(client, ready, headers, factory, db_session, level, product, ok):
    await _set_profile(db_session, ready, "cust1", level)
    p = await factory.product(product)
    body = (await _post(client, await headers("risk"), ready.users["cust1"].id, p.id)).json()
    assert body["code"] == (200 if ok else 1005)
    assert body["data"]["is_suitable"] is ok


async def test_red_line_c1_rejected_for_r2_to_r5(client, ready, headers, factory, db_session):
    """红线：C1 客户对 R2–R5 全部返回 1005（需求口径与内部口径下 C1 都不能买 R3 及以上）。"""
    await _set_profile(db_session, ready, "cust1", "C1")
    h = await headers("cust1")
    for risk in ("R2", "R3", "R4", "R5"):
        p = await factory.product(risk)
        body = (await _post(client, h, ready.users["cust1"].id, p.id)).json()
        assert body["code"] == 1005, risk
        assert body["data"]["is_suitable"] is False
        assert body["data"]["reason_code"] == "LEVEL_EXCEEDED"
        assert body["data"]["risk_level_match"]["max_allowed"] == "R1"
    p1 = await factory.product("R1")
    assert (await _post(client, h, ready.users["cust1"].id, p1.id)).json()["code"] == 200


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"valid_until": "yesterday"}, "ASSESSMENT_EXPIRED"),
        ({"birth": "17"}, "MANUAL_REVIEW"),
        ({"income": Decimal("0"), "assets": Decimal("9999")}, "INCOME_ASSET_LIMIT"),
        ({"level": None}, "ASSESSMENT_MISSING"),
    ],
)
async def test_circuit_breakers_via_api(client, ready, headers, factory, db_session, fields, reason):
    fields = dict(fields)
    if fields.get("valid_until") == "yesterday":
        fields["valid_until"] = today_bj() - timedelta(days=1)
    if fields.get("birth") == "17":
        fields["birth"] = years_ago(18, days=1)
    level = fields.pop("level", "C4")
    await _set_profile(db_session, ready, "cust1", level, **fields)
    p = await factory.product("R3")
    body = (await _post(client, await headers("advisor1"), ready.users["cust1"].id, p.id)).json()
    assert body["code"] == 1005
    assert body["data"]["is_suitable"] is False and body["data"]["reason_code"] == reason


async def test_product_not_found_404(client, ready, headers):
    resp = await _post(client, await headers("risk"), ready.users["cust1"].id, 2**62)
    assert resp.status_code == 404
    assert resp.json()["code"] == 404 and resp.json()["data"] is None


async def test_customer_not_found_404_for_risk_officer(client, ready, headers, factory):
    p = await factory.product("R1")
    resp = await _post(client, await headers("risk"), 2**62, p.id)
    assert resp.status_code == 404


@pytest.mark.parametrize("status", ["暂停", "到期", "清盘"])
async def test_product_not_on_sale_1005(client, ready, headers, factory, status):
    p = await factory.product("R1", status=status)
    body = (await _post(client, await headers("advisor1"), ready.users["cust1"].id, p.id)).json()
    assert body["code"] == 1005
    assert body["data"]["is_suitable"] is False and body["data"]["reason_code"] == "PRODUCT_NOT_ON_SALE"


async def test_matrix_missing_500(client, ready, headers, factory, monkeypatch):
    p = await factory.product("R1")
    monkeypatch.setattr(suit_mod, "matrix_path", lambda: Path("Z:/no/such/suitability.yaml"))
    suit_mod.reset_matrix_cache()
    resp = await _post(client, await headers("advisor1"), ready.users["cust1"].id, p.id)
    assert resp.status_code == 500
    body = resp.json()
    assert body["code"] == 500 and body["data"] is None
    assert "is_suitable" not in resp.text


async def test_bad_body_400(client, ready, headers):
    h = await headers("risk")
    assert (await client.post(URL, json={"customer_id": 1}, headers=h)).status_code == 400
    assert (await client.post(URL, json={"customer_id": 0, "product_id": 1}, headers=h)).status_code == 400
    assert (await client.post(URL, json={"customer_id": "x", "product_id": 1}, headers=h)).status_code == 400


async def test_unauthenticated_401(client, ready):
    assert (await client.post(URL, json={"customer_id": 1, "product_id": 1})).status_code == 401


# ---------------------------------------------------------------- 权限（API 第三节：客本人、顾经名下、风管全部）
@pytest.mark.parametrize(
    ("actor", "target", "allowed"),
    [
        ("cust1", "cust1", True),
        ("cust1", "cust2", False),
        ("advisor1", "cust1", True),
        ("advisor2", "cust1", False),
        ("manager1", "cust1", True),
        ("manager2", "cust1", False),
        ("risk", "cust1", True),
        ("risk", "cust2", True),
        ("admin", "cust2", True),
    ],
)
async def test_object_scope(client, ready, headers, factory, actor, target, allowed):
    p = await factory.product("R3")
    resp = await _post(client, await headers(actor), ready.users[target].id, p.id)
    if allowed:
        assert resp.status_code == 200 and resp.json()["code"] == 200
    else:
        assert resp.status_code == 403 and resp.json()["code"] == 403
        assert resp.json()["data"] is None


async def test_forbidden_before_product_lookup(client, ready, headers):
    """越权时即使产品不存在也返回 403，不泄露产品或客户是否存在。"""
    resp = await _post(client, await headers("cust1"), ready.users["cust2"].id, 2**62)
    assert resp.status_code == 403
    resp = await _post(client, await headers("advisor2"), 2**62, 2**62)
    assert resp.status_code == 403
