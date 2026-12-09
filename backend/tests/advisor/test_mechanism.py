"""投顾"机制解释"意图（验收修复 2026-12-09，FAQ 题 12/13/14）：检索融合、推荐依据、记忆机制问答。

直接调用 agent.handle（不经 HTTP），LLM 用脚本化的假实现（不联网），检索用 FakeRetriever。
记忆用例在 db_session 的回滚事务里改写画像 memory_units，不落库。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest
from sqlalchemy import update

from app.ai.agents.advisor import AdvisorAgent
from app.ai.agents.base import IntentResult
from app.ai.workflows.advisor_graph import route_entry
from app.model.entities import FinCustomerProfile
from app.service.profile_tags import new_memory_unit
from tests.advisor.conftest import ask

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def _scripts(llm, retriever):
    llm.script(
        {
            "向量检索和图谱": ("机制解释", 0.9),
            "参考了我哪些信息": ("机制解释", 0.9),
            "还记得": ("机制解释", 0.9),
            "持仓交集": ("对比分析", 0.9),
        }
    )


def generated(llm) -> list[str]:
    return [call[0]["content"] for call in llm.main.generate_calls]


# -- 意图与权限注册 ---------------------------------------------------------------------
async def test_mechanism_intent_registered_with_readonly_permission():
    agent = AdvisorAgent()
    assert agent.required_permission("机制解释") == "chat.advisor"
    assert route_entry({"intent": IntentResult("机制解释", 0.9)}) == "mechanism"
    assert route_entry({"intent": IntentResult("写操作", 0.9)}) == "reject"


# -- 题 12：检索与融合机制 ---------------------------------------------------------------
async def test_fusion_question_gets_mechanism_ledger_in_prompt(db_session, seed, llm):
    r = await ask(db_session, seed.users["advisor_li"], "你们向量检索和图谱结果是怎么融合的？α/β 权重怎么算？")
    assert r.intent == "机制解释" and r.reply
    prompt = generated(llm)[0]
    assert "RRF" in prompt and "0.6" in prompt and "0.4" in prompt  # 融合权重口径进了提示词
    assert r.tool_calls and any(c["tool"] == "rag_search" for c in r.tool_calls)  # 补充检索执行过
    assert r.suggestions  # 机制解释也有建议话术


async def test_mechanism_does_not_need_customer(db_session, seed, llm):
    r = await ask(db_session, seed.users["advisor_li"], "你们向量检索和图谱结果是怎么融合的？α/β 权重怎么算？")
    assert r.reply and "customer_id" not in r.reply  # 机制问题不要求指定客户


# -- 题 13：推荐理由依据 -----------------------------------------------------------------
async def test_reason_basis_question_mentions_profile_fields(db_session, seed, llm):
    r = await ask(db_session, seed.users["advisor_li"], "你推荐产品时参考了我哪些信息？")
    assert r.intent == "机制解释"
    prompt = generated(llm)[0]
    assert "风险等级" in prompt
    assert "产品类型偏好" in prompt and "行业集中" in prompt  # 台账列出的画像字段


# -- 题 14：记忆机制与真实记忆内容 ---------------------------------------------------------
async def test_memory_question_quotes_recalled_memory(db_session, seed, llm):
    unit = new_memory_unit(
        tag="risk_preference", content="偏好稳健低波动产品", source="客户口述",
        evidence="原话：我不想亏本金", info_type="主观观点",
    )
    await db_session.execute(
        update(FinCustomerProfile).where(FinCustomerProfile.customer_id == seed.customer_a).values(memory_units=[unit])
    )
    r = await ask(
        db_session, seed.users["advisor_li"], "你还记得这位客户上次说过的偏好吗？", customer_id=seed.customer_a
    )
    assert r.intent == "机制解释"
    prompt = generated(llm)[0]
    assert "risk_preference：偏好稳健低波动产品" in prompt  # 真实记忆进了提示词，如实引用
    assert "【客户记忆】\n（暂无该客户的记忆记录）" not in prompt  # 记忆分节不是空态占位


async def test_memory_question_without_memory_says_no_record(db_session, seed, llm):
    await db_session.execute(
        update(FinCustomerProfile).where(FinCustomerProfile.customer_id == seed.customer_a).values(memory_units=[])
    )
    await ask(db_session, seed.users["advisor_li"], "你还记得这位客户上次说过的偏好吗？", customer_id=seed.customer_a)
    prompt = generated(llm)[0]
    assert "暂无该客户的记忆记录" in prompt  # 如实说明，不编造


async def test_memory_question_without_customer_asks_for_one(db_session, seed, llm):
    # 顾问身份没有 customer_id 归属：记忆问题必须指定客户
    r = await ask(db_session, seed.users["advisor_li"], "你还记得上次说过的偏好吗？")
    assert r.intent == "机制解释" and "客户" in r.reply
    assert llm.main.generate_calls == []  # 没有走到生成


# -- 题 10：共同持仓/交集路由到对比分析 ------------------------------------------------------
async def test_common_holdings_intersection_routes_to_compare(db_session, seed, llm, broken_neo4j):
    # 分类脚本把"持仓交集"映射为对比分析；问句带指代"我和这位客户"也不落 clarify
    r = await ask(
        db_session, seed.users["admin"], "我和这位客户的持仓交集有哪些产品？",
        customer_id=seed.customer_a, graph_client=broken_neo4j,
    )
    assert r.intent == "对比分析"  # 路由到已有 GraphRAG 能力，不是 clarify 兜底
    assert "neo4j" in r.degraded  # broken 图谱下如实降级
