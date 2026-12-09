# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""画像接口（FR-201/202/203）：Cache-Aside、视图字段、创建、更新与冲突合并、权限。

ruff: noqa: E501
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.model.entities import FinCustomerProfile
from app.service.assessment import answers_for_total, load_questionnaire
from app.service.profile import cache_delete, profile_cache_key, profile_cache_pointer_key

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


async def _assessed(client, login_as, cust, key="cust1"):
    """先提交一次风评，让画像有正式等级（查询接口对空画像返回 404）。"""
    resp = await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=await login_as(key))
    assert resp.status_code == 200, resp.text


async def _cached_key(redis, customer_id: int) -> str:
    """按当前指针取版本化缓存键；指针不存在说明当前没有可命中的缓存。"""
    version = await redis.get(profile_cache_pointer_key(customer_id))
    assert version is not None
    return profile_cache_key(customer_id, version)


# ---------------------------------------------------------------------------
# 缓存（FR-201）
# ---------------------------------------------------------------------------
async def test_cache_miss_then_hit(client, world, redis_profile_clean, login_as):
    cust = world.users["cust1"]
    h = await login_as("advisor1")
    await _assessed(client, login_as, cust)
    await cache_delete(cust.id)  # 删指针即未命中
    assert not await redis_profile_clean.exists(profile_cache_pointer_key(cust.id))
    r1 = await client.get(f"/api/profile/{cust.id}", headers=h)
    assert r1.status_code == 200
    key = await _cached_key(redis_profile_clean, cust.id)
    assert await redis_profile_clean.exists(key)  # 回源并写入缓存
    r2 = await client.get(f"/api/profile/{cust.id}", headers=h)
    assert r2.json()["data"] == r1.json()["data"]  # 第二次命中，内容一致


async def test_cache_hit_renews_ttl(client, world, redis_profile_clean, login_as):
    cust = world.users["cust1"]
    h = await login_as("advisor1")
    await _assessed(client, login_as, cust)
    await client.get(f"/api/profile/{cust.id}", headers=h)
    key = await _cached_key(redis_profile_clean, cust.id)
    await redis_profile_clean.expire(key, 100)  # 人为缩短 TTL
    assert (await redis_profile_clean.ttl(key)) <= 100
    await client.get(f"/api/profile/{cust.id}", headers=h)  # 命中应续期
    ttl = await redis_profile_clean.ttl(key)
    assert ttl > 100
    assert ttl <= get_settings().PROFILE_CACHE_TTL_SECONDS


async def test_update_deletes_cache(client, world, redis_profile_clean, login_as):
    cust = world.users["cust1"]
    h = await login_as("advisor1")
    await _assessed(client, login_as, cust)
    await client.get(f"/api/profile/{cust.id}", headers=h)
    key = await _cached_key(redis_profile_clean, cust.id)
    assert await redis_profile_clean.exists(key)
    resp = await client.put(f"/api/profile/{cust.id}", json={"fields": {"total_assets": "1250000"}}, headers=h)
    assert resp.status_code == 200, resp.text
    # 先写库后删缓存（FR-201）：删指针即失效，旧版本键不再被引用
    assert not await redis_profile_clean.exists(profile_cache_pointer_key(cust.id))


async def test_cache_key_is_versioned_after_update(client, world, redis_profile_clean, login_as):
    """画像版本变化后缓存键随之变化：旧版本键即使还在，也不会再被读到。"""
    cust = world.users["cust1"]
    h = await login_as("advisor1")
    await _assessed(client, login_as, cust)
    await client.get(f"/api/profile/{cust.id}", headers=h)
    old_key = await _cached_key(redis_profile_clean, cust.id)

    resp = await client.put(f"/api/profile/{cust.id}", json={"fields": {"occupation": "教师"}}, headers=h)
    assert resp.status_code == 200, resp.text
    await client.get(f"/api/profile/{cust.id}", headers=h)
    new_key = await _cached_key(redis_profile_clean, cust.id)

    assert new_key != old_key
    assert new_key.endswith(f":v{resp.json()['data']['profile_version']}")


# ---------------------------------------------------------------------------
# 查询视图
# ---------------------------------------------------------------------------
async def test_customer_view_hides_judge_and_conflicts(client, world, redis_profile_clean, login_as):
    cust = world.users["cust1"]
    await _assessed(client, login_as, cust)
    data = (await client.get(f"/api/profile/{cust.id}", headers=await login_as("cust1"))).json()["data"]
    assert "judge_score" not in data and "judge_level_code" not in data and "tag_conflicts" not in data
    assert data["risk_score"] == 50 and data["risk_level_code"]


async def test_staff_view_has_judge_and_masks_pii(client, world, redis_profile_clean, db_session, add_customer, login_as):
    cust = await add_customer(
        "pii1",
        advisor="advisor1",
        manager="manager1",
        real_name="张三丰",
        phone="13812345678",
        id_card="110105199903151234",
        bank_card="6222020000000013245",
    )
    await client.post(f"/api/profile/{cust.id}/assessment", json=_submit_body(), headers=await login_as("advisor1"))
    data = (await client.get(f"/api/profile/{cust.id}", headers=await login_as("advisor1"))).json()["data"]
    assert "judge_score" in data and "judge_level_code" in data and "tag_conflicts" in data
    assert data["phone"] == "138****5678"  # 员工视图掩码（OQ-16）
    assert data["id_card"] == "110***********1234"
    assert data["bank_card"] == "***************3245"
    assert data["real_name"] == "张三丰"  # 员工视图姓名全名


async def test_missing_profile_returns_404(client, world, redis_profile_clean, db_session, add_customer, login_as):
    # 完全没有画像行
    cust = await add_customer("np2", advisor="advisor1", manager="manager1", with_profile=False)
    resp = await client.get(f"/api/profile/{cust.id}", headers=await login_as("admin"))
    assert resp.status_code == 404
    assert resp.json()["message"] == "请先完成风险测评"
    # 有画像行但没有正式等级（空画像，FR-808）
    cust2 = world.users["cust1"]
    resp2 = await client.get(f"/api/profile/{cust2.id}", headers=await login_as("advisor1"))
    assert resp2.status_code == 404
    assert resp2.json()["message"] == "请先完成风险测评"


# ---------------------------------------------------------------------------
# 创建与更新
# ---------------------------------------------------------------------------
async def test_create_profile_with_dialogue_extracts_tags(client, world, redis_profile_clean, db_session, add_customer, login_as, fake_llm):
    fake_llm({"tags": [{"tag": "risk_preference", "value": "保守", "evidence": "我不能接受本金亏损"}]})
    cust = await add_customer("np3", with_profile=False)
    resp = await client.post(
        "/api/profile/create",
        json={"customer_id": cust.id, "fields": {"occupation": "退休教师", "annual_income": "96000"},
              "dialogue_text": "我不能接受本金亏损，只想稳稳的"},
        headers=await login_as("advisor1"),
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["customer_id"] == cust.id and data["profile_version"] == 1
    tags = data["extracted_tags"]
    assert len(tags) == 1
    # FR-202 验收五字段
    assert set(tags[0]) == {"tag", "value", "source", "confidence", "evidence"}
    assert tags[0]["source"] == "AI对话提取" and tags[0]["confidence"] == 0.6

    profile = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id))).one()
    assert profile.advisor_id == world.users["advisor1"].id  # 归属操作顾问
    assert profile.occupation == "退休教师"
    assert len(profile.memory_units) == 1
    assert profile.judge_score is not None  # 创建时跑研判

    # 画像已存在返回 400
    resp2 = await client.post("/api/profile/create", json={"customer_id": cust.id}, headers=await login_as("advisor1"))
    assert resp2.status_code == 400


async def test_create_profile_llm_failure_degrades(client, world, redis_profile_clean, add_customer, login_as):
    class BrokenLLM:
        async def chat_json(self, messages, **_kw):
            raise RuntimeError("LLM down")

    from app.ai.llm.client import set_llm_client

    set_llm_client(BrokenLLM())
    try:
        cust = await add_customer("np4", with_profile=False)
        resp = await client.post(
            "/api/profile/create",
            json={"customer_id": cust.id, "dialogue_text": "随便聊聊"},
            headers=await login_as("advisor1"),
        )
        assert resp.status_code == 200  # 降级为空标签，不阻断创建
        assert resp.json()["data"]["extracted_tags"] == []
    finally:
        set_llm_client(None)


async def test_create_profile_permission(client, world, redis_profile_clean, add_customer, login_as):
    cust = await add_customer("np5", with_profile=False)
    for role in ("manager1", "risk", "admin", "cust1"):
        resp = await client.post("/api/profile/create", json={"customer_id": cust.id}, headers=await login_as(role))
        assert resp.status_code == 403, role


async def test_update_tags_conflict_rules_via_api(client, world, redis_profile_clean, db_session, login_as):
    cust = world.users["cust1"]
    h = await login_as("advisor1")
    await _assessed(client, login_as, cust)

    # 用户自述先写入
    r1 = await client.put(
        f"/api/profile/{cust.id}",
        json={"tags": [{"tag": "risk_preference", "content": "稳健", "source": "用户自述", "evidence": "可以接受小幅波动"}]},
        headers=h,
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["data"]["applied"][0]["action"] == "added"

    # 风评问卷（0.9）覆盖用户自述（0.4）
    r2 = await client.put(
        f"/api/profile/{cust.id}",
        json={"tags": [{"tag": "risk_preference", "content": "保守", "source": "风评问卷", "evidence": "问卷"}]},
        headers=h,
    )
    assert r2.json()["data"]["applied"][0]["rule"] == "高置信覆盖低置信"

    # 默认值（0.2）不能覆盖风评问卷：拒绝但记录
    r3 = await client.put(
        f"/api/profile/{cust.id}",
        json={"tags": [{"tag": "risk_preference", "content": "激进", "source": "默认值", "evidence": ""}]},
        headers=h,
    )
    data = r3.json()["data"]
    assert data["rejected"][0]["reason"] == "低置信不覆盖高置信"
    assert data["conflicts"][0]["rule"] == "低置信不覆盖高置信"

    profile = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id))).one()
    active = [u for u in profile.memory_units if u["tag"] == "risk_preference" and u["status"] == "active"]
    assert len(active) == 1 and active[0]["content"] == "保守"
    assert len(profile.tag_conflicts) == 2
    # 版本随每次更新递增
    assert profile.profile_version >= 4


async def test_update_confidence_score(client, world, redis_profile_clean, db_session, login_as):
    cust = world.users["cust1"]
    h = await login_as("advisor1")
    await _assessed(client, login_as, cust)
    await client.put(
        f"/api/profile/{cust.id}",
        json={"tags": [
            {"tag": "risk_preference", "content": "保守", "source": "风评问卷", "evidence": "问卷"},
            {"tag": "investment_goal", "content": "保值", "source": "用户自述", "evidence": "原话"},
        ]},
        headers=h,
    )
    profile = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id))).one()
    assert float(profile.confidence_score) == 0.65  # (0.9 + 0.4) / 2


async def test_update_permissions(client, world, redis_profile_clean, login_as):
    cust1, cust2 = world.users["cust1"], world.users["cust2"]
    body = {"fields": {"total_assets": "99999"}}
    # 客户经理能看、不能改（API 三）
    assert (await client.put(f"/api/profile/{cust1.id}", json=body, headers=await login_as("manager1"))).status_code == 403
    # 顾问改别的顾问名下客户 → 403
    assert (await client.put(f"/api/profile/{cust2.id}", json=body, headers=await login_as("advisor1"))).status_code == 403
    # 客户自己也不能改（profile.edit 只授予顾问）
    assert (await client.put(f"/api/profile/{cust1.id}", json=body, headers=await login_as("cust1"))).status_code == 403


async def test_view_permissions(client, world, redis_profile_clean, login_as):
    cust1, cust2 = world.users["cust1"], world.users["cust2"]
    await _assessed(client, login_as, cust1)
    await _assessed(client, login_as, cust2, key="cust2")
    # 客户查别的客户 → 403
    assert (await client.get(f"/api/profile/{cust2.id}", headers=await login_as("cust1"))).status_code == 403
    # 顾问查别的顾问名下客户 → 403
    assert (await client.get(f"/api/profile/{cust2.id}", headers=await login_as("advisor1"))).status_code == 403
    # 客户经理能看名下客户
    assert (await client.get(f"/api/profile/{cust1.id}", headers=await login_as("manager1"))).status_code == 200
    # 风控专员、管理员能看全部客户
    assert (await client.get(f"/api/profile/{cust2.id}", headers=await login_as("risk"))).status_code == 200
    assert (await client.get(f"/api/profile/{cust1.id}", headers=await login_as("admin"))).status_code == 200
    # 客户经理查别的经理名下客户 → 403
    assert (await client.get(f"/api/profile/{cust2.id}", headers=await login_as("manager1"))).status_code == 403


async def test_update_version_incremented_and_fields_applied(client, world, redis_profile_clean, db_session, login_as):
    cust = world.users["cust1"]
    h = await login_as("advisor1")
    await _assessed(client, login_as, cust)
    before = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id))).one()
    v0 = int(before.profile_version)
    resp = await client.put(f"/api/profile/{cust.id}", json={"fields": {"total_assets": "1250000", "occupation": "外科副主任医师"}}, headers=h)
    assert resp.status_code == 200
    assert resp.json()["data"]["profile_version"] == v0 + 1
    after = (
        await db_session.scalars(
            select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id).execution_options(populate_existing=True)
        )
    ).one()
    assert float(after.total_assets) == 1250000.0
    assert int(after.profile_version) == v0 + 1
    assert after.occupation == "外科副主任医师"
    # 研判用到的字段变了，judge_score 应重算
    assert after.judge_score is not None
