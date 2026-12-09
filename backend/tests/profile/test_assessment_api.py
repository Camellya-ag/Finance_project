# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""风评提交接口（FR-207）：计算与回写、幂等、400 校验、缓存失效、权限、历史。

ruff: noqa: E501
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from app.model.entities import FinCustomerProfile, FinRiskAssessment
from app.service.assessment import answers_for_total, load_questionnaire
from app.service.profile import profile_cache_pointer_key

pytestmark = pytest.mark.db

V1 = load_questionnaire()["version"]


def _submit_body(**kw):
    body = {
        "request_id": f"t-{uuid.uuid4().hex[:12]}",
        "questionnaire_version": V1,
        "answers": answers_for_total(50),
    }
    body.update(kw)
    return body


async def test_submit_writes_assessment_and_profile(client, world, redis_profile_clean, db_session, login_as):
    cust = world.users["cust1"]
    resp = await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=await login_as("cust1"))
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total_score"] == 50 and data["risk_level_code"] == "C3" and data["risk_level"] == "平衡型"
    # valid_until = 评估日 + 1 年
    valid_until = date.fromisoformat(data["valid_until"])
    assert valid_until == date.today().replace(year=date.today().year + 1)
    assert data["formal_risk_level_code"] in {"C1", "C2", "C3", "C4", "C5"}

    row = (await db_session.scalars(select(FinRiskAssessment).where(FinRiskAssessment.customer_id == cust.id))).one()
    assert row.total_score == 50
    assert row.assessor_type == "AI评估" and row.operator_id is None  # 客户自评
    assert row.questionnaire_version == V1

    profile = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id))).one()
    assert profile.risk_score == 50
    assert profile.assessment_valid_until == valid_until
    assert profile.profile_version == 2  # 初始 1，提交后 +1
    assert profile.judge_score is not None and profile.judge_level_code is not None  # 重跑研判
    assert profile.risk_level_code is not None


async def test_submit_by_advisor_is_manual_assessment(client, world, redis_profile_clean, db_session, login_as):
    cust = world.users["cust1"]  # advisor1 名下
    resp = await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=await login_as("advisor1"))
    assert resp.status_code == 200, resp.text
    row = (await db_session.scalars(select(FinRiskAssessment).where(FinRiskAssessment.customer_id == cust.id))).one()
    assert row.assessor_type == "人工评估"
    assert row.operator_id == world.users["advisor1"].id


async def test_idempotent_same_request_id(client, world, redis_profile_clean, db_session, login_as):
    cust = world.users["cust1"]
    body = _submit_body()
    r1 = await client.post(f"/api/profile/{cust.id}/assessment", json=body, headers=await login_as("cust1"))
    r2 = await client.post(f"/api/profile/{cust.id}/assessment", json=body, headers=await login_as("cust1"))
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["data"] == r2.json()["data"]
    count = await db_session.scalar(select(func.count()).select_from(FinRiskAssessment).where(FinRiskAssessment.customer_id == cust.id))
    assert count == 1  # 只多 1 条（FR-207）


async def test_submit_validation_errors(client, world, redis_profile_clean, login_as):
    cust = world.users["cust1"]
    h = await login_as("cust1")
    answers = answers_for_total(50)
    cases = {
        "incomplete": {**_submit_body(), "answers": answers[:-1]},
        "duplicate_q": {**_submit_body(), "answers": [answers[0], answers[0], *answers[2:]]},
        "bad_option": {**_submit_body(), "answers": [{"q": a["q"], "a": "E"} for a in answers]},
        "bad_version": {**_submit_body(), "questionnaire_version": "v0"},
    }
    for name, body in cases.items():
        resp = await client.post(f"/api/profile/{cust.id}/assessment", json=body, headers=h)
        assert resp.status_code == 400, (name, resp.status_code, resp.text)
    count = (
        await client.get(f"/api/profile/{cust.id}/assessment/history", headers=h)
    ).json()["data"]
    assert count == []  # 全部 400，没有写入


async def test_submit_deletes_cache(client, world, redis_profile_clean, login_as):
    cust = world.users["cust1"]
    h = await login_as("advisor1")
    r = await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=h)
    assert r.status_code == 200
    # 先读一次让缓存写入
    assert (await client.get(f"/api/profile/{cust.id}", headers=h)).status_code == 200
    assert await redis_profile_clean.exists(profile_cache_pointer_key(cust.id))
    # 再提交一次（新的 request_id），缓存必须被删除（FR-207）
    r2 = await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=h)
    assert r2.status_code == 200
    assert not await redis_profile_clean.exists(profile_cache_pointer_key(cust.id))


async def test_alias_endpoint(client, world, redis_profile_clean, db_session, login_as):
    cust = world.users["cust2"]  # advisor2 名下
    body = {**_submit_body(), "customer_id": cust.id}
    resp = await client.post("/api/risk/assessment", json=body, headers=await login_as("advisor2"))
    assert resp.status_code == 200, resp.text
    row = (await db_session.scalars(select(FinRiskAssessment).where(FinRiskAssessment.customer_id == cust.id))).one()
    assert row.total_score == 50


async def test_history_endpoint(client, world, redis_profile_clean, login_as):
    cust = world.users["cust1"]
    h = await login_as("cust1")
    await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=h)
    await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=h)
    data = (await client.get(f"/api/profile/{cust.id}/assessment/history", headers=h)).json()["data"]
    assert len(data) == 2
    assert data[0]["assessment_date"] >= data[1]["assessment_date"]
    assert set(data[0]) >= {"assessment_id", "total_score", "risk_level_code", "valid_until", "assessor_type"}


async def test_submit_permissions(client, world, redis_profile_clean, login_as):
    cust1, cust2 = world.users["cust1"], world.users["cust2"]
    # 客户给别的客户提交 → 403
    r = await client.post(f"/api/profile/{cust2.id}/assessment", json=_submit_body(), headers=await login_as("cust1"))
    assert r.status_code == 403
    # 顾问给别的顾问名下客户提交 → 403（cust2 属于 advisor2）
    r = await client.post(f"/api/profile/{cust2.id}/assessment", json=_submit_body(), headers=await login_as("advisor1"))
    assert r.status_code == 403
    # 客户经理没有 assessment.submit 权限 → 403
    r = await client.post(f"/api/profile/{cust1.id}/assessment", json=_submit_body(), headers=await login_as("manager1"))
    assert r.status_code == 403
    # 风控专员也没有 → 403
    r = await client.post(f"/api/profile/{cust1.id}/assessment", json=_submit_body(), headers=await login_as("risk"))
    assert r.status_code == 403
    assert cust1.id != cust2.id


async def test_submit_creates_missing_profile(client, world, redis_profile_clean, db_session, add_customer, login_as):
    """FR-808 的空画像客户：没有画像行也能提交风评，自动创建画像行。"""
    cust = await add_customer("np1", with_profile=False)
    resp = await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=await login_as("np1"))
    assert resp.status_code == 200, resp.text
    profile = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id))).one()
    assert profile.risk_score == 50 and profile.risk_level_code is not None


async def test_formal_level_takes_more_conservative_and_flags_review(client, world, redis_profile_clean, db_session, login_as):
    """OQ-25：正式等级取问卷与研判中更保守的一个；不一致时 need_manual_review。"""
    cust = world.users["cust1"]
    await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=await login_as("cust1"))
    profile = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id))).one()
    from app.model.enums import risk_rank

    assert risk_rank(profile.risk_level_code) <= risk_rank("C3")  # 不比问卷等级更激进
    assert risk_rank(profile.risk_level_code) <= risk_rank(profile.judge_level_code)  # 也不比研判等级更激进
    expected_flag = 1 if profile.judge_level_code != "C3" else 0
    assert profile.need_manual_review == expected_flag


async def test_valid_until_exactly_one_year(client, world, redis_profile_clean, login_as):
    cust = world.users["cust1"]
    resp = await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=await login_as("cust1"))
    valid_until = date.fromisoformat(resp.json()["data"]["valid_until"])
    today = date.today()
    try:
        expected = today.replace(year=today.year + 1)
    except ValueError:
        expected = today.replace(year=today.year + 1, month=2, day=28)
    assert valid_until == expected
    assert valid_until > today + timedelta(days=360)
