"""记忆闭环（OQ-52）：召回注入、自动抽取触发、抽取合并落库。

- 召回：往画像里塞 active 记忆单元，断言生成提示词里出现【客户长期记忆】分节、
  recall_count 被刷新、无画像/无记忆时降级为空且对话不受影响。
- 抽取触发：monkeypatch base_graph.asyncio.create_task，断言 fire-and-forget 的参数
  （归属客户、脱敏后的消息），任务体不真正执行（真实合并由 extract_and_merge 的单测覆盖）。
- extract_and_merge：直接在 db_session 上跑（假 LLM 走 extract_tags 的 chat_json），
  断言合并进画像 memory_units、乐观锁版本递增。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.ai.workflows import base_graph
from app.model.entities import FinCustomerProfile
from app.service.memory_loop import build_dialogue_text, extract_and_merge, format_memory_block, recall_memories
from app.service.memory_scene import scene_for_agent
from app.service.profile_tags import new_memory_unit
from tests.chat.test_customer_agent import ask

pytestmark = pytest.mark.db


async def _profile_with_units(db, customer_id: int, units: list[dict]) -> FinCustomerProfile:
    """world 夹具已给 t_cust1/t_cust2 建了画像，这里替换其 memory_units。"""
    profile = (
        await db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id))
    ).first()
    assert profile is not None, "world 夹具的测试客户应已有画像"
    profile.memory_units = units
    await db.flush()
    return profile


def _unit(tag: str, content: str, **kw) -> dict:
    return new_memory_unit(tag=tag, content=content, source="AI对话提取", evidence="原话", **kw)


# ---------------------------------------------------------------------------
# 场景映射与格式化（纯函数）
# ---------------------------------------------------------------------------
def test_scene_mapping():
    assert scene_for_agent("customer") == "客户画像"
    assert scene_for_agent("advisor") == "产品推荐"
    assert scene_for_agent("risk") == "知识检索"  # 未知 Agent 回落默认场景


def test_format_memory_block_caps_lines_and_length():
    units = [_unit(f"tag_{i}", "内容" * 100) for i in range(8)]
    block = format_memory_block(units)
    lines = block.splitlines()
    assert len(lines) == 5  # MEMORY_TOP_K
    assert all(len(line) <= 130 for line in lines)  # 单条截断
    assert format_memory_block([]) == ""


def test_build_dialogue_text_includes_turn_and_caps_length():
    history = [{"role": "user", "content": "旧问题"}, {"role": "assistant", "content": "旧回答"}]
    text = build_dialogue_text(history, "我偏好稳健型产品", "好的")
    assert "客户：我偏好稳健型产品" in text and "客户：旧问题" in text
    long_text = build_dialogue_text([], "长" * 3000, "")
    assert len(long_text) <= 1800


# ---------------------------------------------------------------------------
# 召回注入
# ---------------------------------------------------------------------------
async def test_recall_injects_memory_into_generation(db_session, world, llm, retriever):
    cust = world.users["cust1"]
    await _profile_with_units(db_session, cust.id, [_unit("risk_preference", "偏好稳健型产品")])
    llm.script({"起投金额": ("产品咨询", 0.9)})

    reply = await ask(world, db_session, "cust1", "起投金额是多少")
    assert reply.intent == "产品咨询"
    system_prompt = llm.main.generate_calls[0][0]["content"]
    # 断言数据分节注入（说明文字里本来就有这四字，不能只看标题）
    assert "【客户长期记忆】\n- risk_preference" in system_prompt
    assert "risk_preference" in system_prompt and "偏好稳健型产品" in system_prompt

    # 被采用单元的 recall_count 已刷新
    profile = (
        await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust.id))
    ).first()
    unit = next(u for u in profile.memory_units if u["tag"] == "risk_preference")
    assert unit["recall_count"] == 1
    assert unit["last_recall_time"]


async def test_no_profile_degrades_to_empty_memory(db_session, world, llm, retriever):
    # cust2 没有画像：召回降级为空，对话正常
    llm.script({"起投金额": ("产品咨询", 0.9)})
    reply = await ask(world, db_session, "cust2", "起投金额是多少")
    assert reply.intent == "产品咨询"
    system_prompt = llm.main.generate_calls[0][0]["content"]
    # 说明文字里本来就有"【客户长期记忆】"四字（规则条款），判空要看数据分节是否注入
    assert "【客户长期记忆】\n-" not in system_prompt
    assert "memory_recall" not in reply.degraded  # 无画像是正常空态，不算降级


async def test_archived_units_are_not_recalled(db_session, world, llm, retriever):
    cust = world.users["cust1"]
    unit = _unit("old_pref", "过时偏好")
    unit["status"] = "archived"
    await _profile_with_units(db_session, cust.id, [unit])
    llm.script({"起投金额": ("产品咨询", 0.9)})
    await ask(world, db_session, "cust1", "起投金额是多少")
    assert "old_pref" not in llm.main.generate_calls[0][0]["content"]
    assert "【客户长期记忆】\n-" not in llm.main.generate_calls[0][0]["content"]


async def test_recall_rerank_orders_by_scene(db_session, world):
    # 场景重排真的生效：新单元（时效高）排在旧的低置信单元之前
    cust = world.users["cust1"]
    fresh = _unit("fresh_tag", "新鲜偏好")
    stale = _unit("stale_tag", "陈旧偏好")
    stale["create_time"] = "2023-01-01T00:00:00+08:00"
    stale["conflict_count"] = 3
    units = [stale, fresh]  # 故意逆序放入
    await _profile_with_units(db_session, cust.id, units)
    block, adopted = await recall_memories(db_session, cust.id, "客户画像")
    assert adopted[0]["tag"] == "fresh_tag"
    assert block.splitlines()[0].startswith("- fresh_tag")


# ---------------------------------------------------------------------------
# 自动抽取触发
# ---------------------------------------------------------------------------
@pytest.fixture
def capture_extraction():
    """conftest 已把 run_extraction_pass 换成记录器（参数在 base_graph._extraction_calls）。
    后台任务是 fire-and-forget，等一拍事件循环让它落地再读。"""
    import asyncio as _aio

    async def drain() -> list[dict]:
        await _aio.sleep(0.05)
        await _aio.sleep(0.05)
        return list(base_graph._extraction_calls)  # type: ignore[attr-defined]

    return drain


async def test_extraction_triggered_after_reply(db_session, world, llm, retriever, capture_extraction):
    cust = world.users["cust1"]
    await _profile_with_units(db_session, cust.id, [])
    llm.script({"你好": ("闲聊", 0.9)})
    await ask(world, db_session, "cust1", "你好，我偏好稳健型产品")
    calls = await capture_extraction()
    assert len(calls) == 1
    kw = calls[0]
    assert kw["customer_id"] == cust.id
    assert "我偏好稳健型产品" in kw["user_message"]
    assert kw["assistant_text"]  # 本轮助手回复文本


async def test_extraction_skipped_without_customer(db_session, world, llm, retriever, capture_extraction):
    llm.script({"你好": ("闲聊", 0.9)})
    from app.core.security.principal import principal_from_user

    await ask(world, db_session, "cust1", "你好")
    calls = await capture_extraction()
    assert len(calls) == 1  # cust1 本人有归属，触发
    base_graph._extraction_calls.clear()  # type: ignore[attr-defined]
    # 员工 advisor1 代查且未指定客户：customer_id 与 principal.customer_id 都为空
    from app.ai.agents.base import AgentRequest
    from app.ai.agents.customer import CustomerAgent
    from app.ai.memory.short_term import get_short_term_memory
    from tests.chat.conftest import new_sid

    staff = world.users["advisor1"]
    sid = new_sid()
    await get_short_term_memory().ensure_session(sid, staff.id, db_session)
    req = AgentRequest(session_id=sid, message="你好", principal=principal_from_user(staff), trace_id="t")
    await CustomerAgent().handle(req, db_session)
    calls = await capture_extraction()
    assert len(calls) == 0  # 员工本人没有 customer 归属，不抽


# ---------------------------------------------------------------------------
# extract_and_merge 合并落库
# ---------------------------------------------------------------------------
async def test_extract_and_merge_writes_units(db_session, world, monkeypatch):
    cust = world.users["cust1"]
    profile = await _profile_with_units(db_session, cust.id, [])
    version_before = int(profile.profile_version)

    async def fake_extract(text):
        from app.service.profile_tags import ExtractedTag

        return [ExtractedTag(tag="risk_preference", value="稳健", source="AI对话提取", confidence=0.6, evidence="我偏好稳健")]

    monkeypatch.setattr("app.service.memory_loop.extract_tags", fake_extract)
    outcome = await extract_and_merge(db_session, cust.id, "客户：我偏好稳健\n客服：好的")
    assert outcome["applied"] == 1

    await db_session.refresh(profile)
    assert int(profile.profile_version) == version_before + 1
    tags = {u["tag"] for u in profile.memory_units if u["status"] == "active"}
    assert "risk_preference" in tags
    assert float(profile.confidence_score) == pytest.approx(0.6)


async def test_extract_and_merge_no_profile_drops(db_session, world, monkeypatch):
    async def fake_extract(text):
        from app.service.profile_tags import ExtractedTag

        return [ExtractedTag(tag="risk_preference", value="稳健", source="AI对话提取", confidence=0.6, evidence="x")]

    monkeypatch.setattr("app.service.memory_loop.extract_tags", fake_extract)
    # 用一个不存在画像的客户编号（远超现有用户 id 段），验证"不自动建档"的口径
    outcome = await extract_and_merge(db_session, 990000001, "客户：我偏好稳健")
    assert outcome.get("dropped") == "no_profile"


async def test_extract_empty_result_writes_nothing(db_session, world, monkeypatch):
    cust = world.users["cust1"]
    profile = await _profile_with_units(db_session, cust.id, [])
    version_before = int(profile.profile_version)

    async def fake_extract(text):
        return []

    monkeypatch.setattr("app.service.memory_loop.extract_tags", fake_extract)
    outcome = await extract_and_merge(db_session, cust.id, "客户：申购后多久确认")
    assert outcome == {"extracted": 0, "applied": 0, "rejected": 0}
    await db_session.refresh(profile)
    assert int(profile.profile_version) == version_before  # 空结果不动画像


# ---------------------------------------------------------------------------
# 标签归一（OQ-55 追加）：LLM 同义别名归一到规范名，避免同一含义分裂成多个 active 单元
# ---------------------------------------------------------------------------
def test_canonical_tag_aliases():
    from app.service.profile_tags import canonical_tag

    assert canonical_tag("investment_preference") == "product_preference"
    assert canonical_tag("investment_product_preference") == "product_preference"
    assert canonical_tag("product_type_preference") == "product_preference"
    assert canonical_tag("product_preference") == "product_preference"
    assert canonical_tag("custom_unknown_tag") == "custom_unknown_tag"  # 未知名原样保留


def test_normalize_extraction_applies_canonical_tag():
    from app.service.profile_tags import normalize_extraction

    item = normalize_extraction({"tag": "investment_product_preference", "value": "债券基金", "evidence": "我喜欢买债券基金"})
    assert item is not None and item.tag == "product_preference"


async def test_extract_and_merge_alias_merges_into_same_unit(db_session, world, monkeypatch):
    """画像里已有 product_preference 时，别名 investment_preference 的重复抽取
    应合并进同一单元（confirmed）而不是并存两个 active。"""
    cust = world.users["cust1"]
    existing = [{
        "id": "u1", "tag": "product_preference", "content": "债券基金", "source": "AI对话提取",
        "status": "active", "evidence": "我只想买债券基金", "info_type": "客观事实",
        "confidence": 0.6, "create_time": "2026-12-08T18:00:00+08:00",
        "update_time": "2026-12-08T18:00:00+08:00", "valid_until": "2027-12-08",
        "recall_count": 0, "conflict_count": 0, "evidence_count": 1,
        "last_recall_time": None, "source_confidence": 0.6,
    }]
    profile = await _profile_with_units(db_session, cust.id, existing)

    # 归一发生在 normalize_extraction（extract_tags 内部），这里直接走真 extract_tags 的下游：
    # fake_extract 返回的 ExtractedTag 已是归一后的名字（与生产一致），验证 merge 端 confirmed 语义
    async def fake_extract(text):
        from app.service.profile_tags import ExtractedTag, canonical_tag

        tag = canonical_tag("investment_preference")  # 模拟 LLM 别名经归一后的结果
        return [ExtractedTag(tag=tag, value="债券基金", source="AI对话提取", confidence=0.6, evidence="我喜欢买债券基金")]

    monkeypatch.setattr("app.service.memory_loop.extract_tags", fake_extract)
    outcome = await extract_and_merge(db_session, cust.id, "客户：我喜欢买债券基金")
    assert outcome["applied"] == 1
    await db_session.refresh(profile)
    actives = [u for u in profile.memory_units if u.get("status") == "active" and u["tag"] == "product_preference"]
    assert len(actives) == 1  # 同一单元合并，不并存
    assert actives[0]["evidence_count"] == 2
