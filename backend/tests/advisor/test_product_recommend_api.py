"""产品推荐接口 POST /api/product/recommend（API 2.6，FR-405、FR-406、FR-209、NFR-12）。

数据在回滚事务里自建：world 夹具造用户与客户（cust1 归 advisor1，cust2 归 advisor2），
products 夹具把种子产品全部改"暂停"、再插 4 款 R1 受控产品，断言只针对这些自建记录。
角色与范围、参数校验分别用一张参数化表。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.model.entities import FinCustomerProfile, FinProduct, FinRiskAlert, SysUser
from app.service.suitability import today_bj
from tests.conftest import login

pytestmark = pytest.mark.db

RISK = {"code": "C1", "name": "保守型"}


async def _login(client, key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {await login(client, f't_{key}')}"}


@pytest.fixture
async def tokens(client, world, redis_clean):
    keys = ("cust1", "advisor1", "advisor2", "manager1", "risk", "admin", "analyst")
    return {key: await _login(client, key) for key in keys}


@pytest.fixture
async def products(db_session, world):
    """受控产品：种子产品全部暂停（同事务回滚，不影响库），再插 4 款在售 R1。"""
    await db_session.execute(update(FinProduct).values(status="暂停"))
    rows = [
        FinProduct(
            product_code=f"TR{uuid4().hex[:8]}",
            product_name=f"测试货币{i}号",
            product_type="货币基金",
            risk_level="R1",
            expected_return=Decimal("2.1000") + Decimal(i) / 10,
            min_amount=Decimal("1000"),
            term_days=0,
            fund_manager="测试经理",
            nav=Decimal("1.000000"),
            nav_date=date(2026, 12, 1),
            purchase_fee_rate=Decimal("0"),
            redeem_fee_rate=Decimal("0"),
            status="在售",
        )
        for i in range(1, 5)
    ]
    db_session.add_all(rows)
    await db_session.flush()
    return rows


async def _make_c1_customer(db_session, world, key: str, *, valid_until=None) -> SysUser:
    """给 world 里的客户一份 C1 画像（默认有效，可传 valid_until 制造过期风评）。

    不用 core update()：它的 synchronize_session 不会把新值写进 identity map 里
    未加载的实例属性，端点里 db.get 会读到旧值（出生日期为 NULL）。ORM 赋值 + flush 没有这个问题。
    """
    cust = world.users[key]
    cust.birth_date = date(1981, 3, 3)
    profile = await db_session.scalar(
        select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id)
    )
    assert profile is not None  # world 夹具保证画像行存在（只带归属字段）
    profile.risk_level = RISK["name"]
    profile.risk_level_code = RISK["code"]
    profile.assessment_valid_until = valid_until if valid_until is not None else today_bj() + timedelta(days=300)
    profile.annual_income = Decimal("120000")
    profile.total_assets = Decimal("500000")
    await db_session.flush()
    return cust


async def _post(client, customer_id, token, **extra):
    return await client.post("/api/product/recommend", json={"customer_id": customer_id, **extra}, headers=token)


# -- 角色与范围（参数化表） -----------------------------------------------------------
@pytest.mark.parametrize(
    "who,expect",
    [
        ("advisor1", 200),  # 顾问查名下客户（cust1 归 advisor1）
        ("risk", 200),  # 风控专员全部只读
        ("admin", 200),  # 管理员全部只读
        ("cust1", 403),  # 客户没有 product.recommend
        ("manager1", 403),  # 客户经理没有 product.recommend
        ("analyst", 403),  # 内部员工没有 product.recommend
    ],
)
async def test_role_and_scope(db_session, client, tokens, world, products, who, expect):
    cust = await _make_c1_customer(db_session, world, "cust1")
    r = await _post(client, cust.id, tokens[who])
    assert r.status_code == expect, (who, r.text)
    if expect == 200:
        assert r.json()["code"] == 200 and r.json()["data"]["recommendations"]


async def test_advisor_cannot_recommend_another_advisors_customer(db_session, client, tokens, world, products):
    """advisor1 查 cust2（归 advisor2）在对象级授权被 403；对照 advisor2 查名下 cust2 放行。"""
    cust2 = await _make_c1_customer(db_session, world, "cust2")
    r = await _post(client, cust2.id, tokens["advisor1"])
    assert r.status_code == 403
    r = await _post(client, cust2.id, tokens["advisor2"])
    assert r.status_code == 200 and r.json()["code"] == 200, r.text


async def test_unauthenticated_is_401(client, world):
    r = await client.post("/api/product/recommend", json={"customer_id": world.users["cust1"].id})
    assert r.status_code == 401


# -- 结果内容 -------------------------------------------------------------------------
async def test_c1_customer_only_gets_r1(db_session, client, tokens, world, products):
    cust = await _make_c1_customer(db_session, world, "cust1")
    r = await _post(client, cust.id, tokens["advisor1"])
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["customer_id"] == cust.id and d["risk_level_code"] == "C1" and d["rule_version"] == "v1-requirement"
    assert len(d["recommendations"]) == 3  # 默认 3 款
    mine = {p.id for p in products}
    assert {x["product_id"] for x in d["recommendations"]} <= mine
    assert {x["risk_level"] for x in d["recommendations"]} == {"R1"}
    keys = {"customer_id", "risk_level_code", "rule_version", "recommendations", "filtered_out", "risk_alert_notice"}
    assert keys <= set(d)  # 结构与 API 2.6 一致
    assert d["filtered_out"] >= 0


@pytest.mark.parametrize("count,expect_len", [(1, 1), (2, 2), (4, 4), (5, 4)])
async def test_count_takes_effect_and_shortage_is_honest(db_session, client, tokens, world, products, count, expect_len):
    """count 生效；合格只有 4 款时 count=5 如实返回 4 款（FR-406）。"""
    cust = await _make_c1_customer(db_session, world, "cust1")
    r = await _post(client, cust.id, tokens["advisor1"], count=count)
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]["recommendations"]) == expect_len


async def test_every_recommendation_cites_a_profile_field(db_session, client, tokens, world, products):
    """每条理由至少引用 1 个画像字段，值与画像一致（FR-406）。"""
    cust = await _make_c1_customer(db_session, world, "cust1")
    r = await _post(client, cust.id, tokens["advisor1"])
    for rec in r.json()["data"]["recommendations"]:
        cited = [x for x in rec["reasons"] if x["profile_field"]]
        assert cited, rec
        first = cited[0]
        assert first["profile_field"] == "risk_level_code" and first["value"] == "C1"
        assert "C1" in first["text"]


async def test_open_alert_adds_risk_alert_notice(db_session, client, tokens, world, products):
    cust = await _make_c1_customer(db_session, world, "cust1")
    alert = FinRiskAlert(
        alert_no=f"T{uuid4().hex[:20]}",
        customer_id=cust.id,
        alert_source="规则命中",
        alert_type="疑似洗钱",
        alert_level="高",
        status="未处理",
        confidence=Decimal("0.85"),
        trigger_rules=["RW-001"],
        history_hits=[],
        transaction_ids=[],
    )
    db_session.add(alert)
    await db_session.flush()
    r = await _post(client, cust.id, tokens["advisor1"])
    assert r.status_code == 200, r.text
    notice = r.json()["data"]["risk_alert_notice"]
    assert notice and alert.alert_no in notice and "红色风控预警" in notice


async def test_no_open_alert_notice_is_null(db_session, client, tokens, world, products):
    cust = await _make_c1_customer(db_session, world, "cust1")
    r = await _post(client, cust.id, tokens["advisor1"])
    assert r.status_code == 200, r.text
    assert r.json()["data"]["risk_alert_notice"] is None


# -- 风评过期 -------------------------------------------------------------------------
async def test_expired_assessment_returns_1005(db_session, client, tokens, world, products):
    cust = await _make_c1_customer(db_session, world, "cust1", valid_until=today_bj() - timedelta(days=1))
    r = await _post(client, cust.id, tokens["advisor1"])
    assert r.status_code == 200  # 业务码 HTTP 一律 200（API 1.3）
    body = r.json()
    assert body["code"] == 1005 and body["data"]["reason_code"] == "ASSESSMENT_EXPIRED"


# -- 不存在的客户 -----------------------------------------------------------------------
@pytest.mark.parametrize("who,expect", [("advisor1", 403), ("admin", 404)])
async def test_missing_customer(db_session, client, tokens, world, products, who, expect):
    """按现有授权行为：顾问对不存在（无归属记录）的客户在对象级授权处被 403；
    风控专员、管理员授权通过，由推荐服务报 404。"""
    max_id = await db_session.scalar(select(SysUser.id).order_by(SysUser.id.desc()).limit(1))
    r = await _post(client, (max_id or 0) + 100000, tokens[who])
    assert r.status_code == expect, (who, r.text)


# -- 参数校验（参数化表） ---------------------------------------------------------------
@pytest.mark.parametrize("count", [0, 11])
async def test_count_out_of_range_is_400(db_session, client, tokens, world, products, count):
    cust = await _make_c1_customer(db_session, world, "cust1")
    r = await _post(client, cust.id, tokens["advisor1"], count=count)
    assert r.status_code == 400 and r.json()["code"] == 400


async def test_customer_id_must_be_positive(client, tokens, world):
    r = await _post(client, 0, tokens["advisor1"])
    assert r.status_code == 400
