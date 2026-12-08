"""投顾 Agent（FR-407）：4 类意图路由与内容、对象级授权、脱敏、图谱降级、风评过期、流式。

直接调用 agent.handle（不经 HTTP），LLM 用脚本化的假实现（不联网），写库都在回滚的事务里。
图谱、种子数据用真实的 Neo4j 和 MySQL，连不上或没导入时 skip 并说明；降级用例用 broken_neo4j。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from app.ai.agents.advisor import FALLBACK_TEXT, AdvisorAgent
from app.ai.llm.client import LLMUnavailableError
from app.core.exceptions import ForbiddenError
from app.core.security.policy import authorize
from app.core.security.principal import principal_from_user
from app.model.entities import ConversationArchive, FinCustomerProfile, FinHoldings
from app.service.ranking import get_weights
from app.service.suitability import today_bj
from tests.advisor.conftest import ask, new_sid

pytestmark = pytest.mark.db

NO_GRAPH_NOTICE = "图谱服务不可用，无法判断行业穿透"


@pytest.fixture(autouse=True)
def _scripts(llm, retriever):
    llm.script(
        {
            "推荐": ("产品推荐", 0.92),
            "持仓集中": ("持仓分析", 0.93),
            "资产配置比例": ("资产配置", 0.91),
            "共同持仓": ("对比分析", 0.9),
            "基金经理": ("对比分析", 0.9),
        }
    )


def generated(llm) -> list[str]:
    """送到 LLM 生成回答的系统提示词（假传输层看到的，已脱敏）。"""
    return [call[0]["content"] for call in llm.main.generate_calls]


def all_sent(llm) -> str:
    return "\n".join(m["content"] for call in [*llm.main.classify_calls, *llm.main.generate_calls] for m in call)


# -- 4 类意图路由与内容（FR-407）----------------------------------------------------------
async def test_recommend_intent_customer_b_only_r1(db_session, seed, llm, graph_client):
    r = await ask(db_session, seed.users["advisor_zhou"], "帮客户推荐几款产品", customer_id=seed.customer_b)
    assert (r.intent, r.agent_type) == ("产品推荐", "advisor")
    recs = r.to_data()["recommendations"]
    assert len(recs) == 3 and {x["risk_level"] for x in recs} == {"R1"}
    assert r.to_data()["reasoning"] and "risk_alert_notice" in r.to_data()
    prompt = generated(llm)[0]
    assert all(x["product_name"] in prompt for x in recs)
    assert all(x["reasons"] and any(y["profile_field"] for y in x["reasons"]) for x in recs)
    assert r.reply and r.suggestions


async def test_recommend_intent_customer_a_has_no_r5(db_session, seed, llm, graph_client):
    r = await ask(db_session, seed.users["advisor_li"], "给客户推荐产品", customer_id=seed.customer_a)
    recs = r.to_data()["recommendations"]
    assert recs and "R5" not in {x["risk_level"] for x in recs}


async def test_holdings_intent_returns_industry_distribution_summing_to_100(db_session, seed, llm, graph_client):
    r = await ask(db_session, seed.users["advisor_li"], "该客户的持仓集中在哪些行业", customer_id=seed.customer_a)
    assert r.intent == "持仓分析"
    dist = r.to_data()["industry_distribution"]
    assert dist and sum(Decimal(str(d["ratio"])) for d in dist) == Decimal("100.00")
    prompt = generated(llm)[0]
    assert all(f"{d['industry']}：{d['ratio']:.2f}%" in prompt for d in dist)
    assert r.to_data()["markets"] and all(m in prompt for m in r.to_data()["markets"])
    held = (await db_session.scalars(
        select(func.count()).select_from(FinHoldings).where(
            FinHoldings.customer_id == seed.customer_a, FinHoldings.status == "持有中"
        )
    )).one()
    assert len(r.to_data()["holdings"]) == held and prompt.endswith("说明：无")


async def test_allocation_intent_uses_configured_ratios(db_session, seed, llm, graph_client):
    r = await ask(db_session, seed.users["advisor_li"], "该客户的资产配置比例怎么建议", customer_id=seed.customer_a)
    assert r.intent == "资产配置"
    alloc = r.to_data()["allocation"]
    assert alloc["risk_level_code"] == "C4" and alloc["ratios"] == get_weights().allocation["C4"]
    assert sum(alloc["ratios"].values()) == 100
    prompt = generated(llm)[0]
    assert all(f"{k} {v}%" in prompt for k, v in alloc["ratios"].items())


async def test_compare_intent_common_holdings_is_the_intersection(db_session, seed, llm, graph_client):
    # 王建国与陈秀兰的种子持仓没有交集；张晓明与陈秀兰共有 XX短债优选债券A（OQ-50 后改用它俩）
    r = await ask(db_session, seed.users["admin"], "张晓明和陈秀兰有什么共同持仓")
    assert r.intent == "对比分析"
    common = r.to_data()["common_holdings"]
    cypher = await graph_client.read(
        "MATCH (:Customer {customer_id:$a})-[:INVESTS_IN]->(p:Product)<-[:INVESTS_IN]-(:Customer {customer_id:$b}) RETURN p.product_name AS n",
        a=seed.users["zhangxiaoming"].id,
        b=seed.customer_b,
    )
    assert cypher and [c["product_name"] for c in common] == [x["n"] for x in cypher]
    assert cypher[0]["n"] in generated(llm)[0]


async def test_compare_intent_manager_other_products(db_session, seed, llm, graph_client):
    r = await ask(db_session, seed.users["risk_qian"], "稳健增利债券A的基金经理还管理哪些产品")
    assert r.intent == "对比分析"
    prompt = generated(llm)[0]
    assert "XX短债优选债券A" in prompt and "XX稳健增利债券C" in prompt and "李明哲" in prompt
    assert r.to_data()["entities"]["products"] == ["XX稳健增利债券A"]


# -- 对象级授权 ---------------------------------------------------------------------
async def test_advisor_cannot_ask_about_customers_not_under_them(db_session, seed, llm, graph_client):
    with pytest.raises(ForbiddenError):  # 请求里指定的客户：骨架的对象级授权
        await ask(db_session, seed.users["advisor_li"], "帮客户推荐几款产品", customer_id=seed.customer_b)
    with pytest.raises(ForbiddenError):  # 问题里点名的客户：实体识别时逐个授权
        await ask(db_session, seed.users["advisor_li"], "陈秀兰的持仓集中在哪些行业")
    assert llm.main.generate_calls == []  # 没有任何数据送到 LLM


async def test_advisor_can_ask_about_own_customer_by_name_or_alias(db_session, seed, llm, graph_client):
    r = await ask(db_session, seed.users["advisor_zhou"], "陈秀兰的持仓集中在哪些行业")
    assert r.intent == "持仓分析" and r.to_data()["industry_distribution"]


async def test_advisor_agent_cannot_place_orders_even_for_advisor_role(db_session, seed):
    AdvisorAgent()  # 登记能力上限
    with pytest.raises(ForbiddenError):
        await authorize(principal_from_user(seed.users["advisor_li"]), "order.purchase", via_agent="advisor", db=db_session)


async def test_unknown_intent_is_fail_closed():
    agent = AdvisorAgent()
    assert agent.required_permission("写操作") == "chat.unknown"
    with pytest.raises(ForbiddenError):
        agent.get_handler("写操作")


# -- 追问、缺客户、同名 --------------------------------------------------------------------
async def test_low_confidence_asks_to_clarify(db_session, seed, llm):
    r = await ask(db_session, seed.users["advisor_zhou"], "随便聊聊吧", customer_id=seed.customer_b)
    assert r.intent == "clarify" and llm.main.generate_calls == []


async def test_missing_customer_asks_for_one(db_session, seed, llm, broken_neo4j):
    r = await ask(db_session, seed.users["advisor_li"], "给他推荐产品", graph_client=broken_neo4j)
    assert r.intent == "产品推荐" and "customer_id" in r.reply and llm.main.generate_calls == []


async def test_same_name_customers_ask_for_customer_id(db_session, seed, wjg_twin, llm, broken_neo4j):
    r = await ask(db_session, seed.users["admin"], "王建国的持仓集中在哪些行业", graph_client=broken_neo4j)
    assert "多位客户" in r.reply and "customer_id" in r.reply and llm.main.generate_calls == []


# -- 风评过期 -----------------------------------------------------------------------
async def test_expired_assessment_gives_no_recommendation_and_says_why(db_session, seed, llm, broken_neo4j):
    await db_session.execute(
        update(FinCustomerProfile)
        .where(FinCustomerProfile.customer_id == seed.customer_b)
        .values(assessment_valid_until=today_bj() - timedelta(days=1))
    )
    r = await ask(
        db_session, seed.users["advisor_zhou"], "帮客户推荐几款产品", customer_id=seed.customer_b, graph_client=broken_neo4j
    )
    assert r.to_data()["recommendations"] == [] and r.to_data()["reason_code"] == "ASSESSMENT_EXPIRED"
    assert "风险测评已过期" in r.reply and llm.main.generate_calls == []


# -- Neo4j 不可用：不静默 -------------------------------------------------------------
async def test_holdings_without_graph_says_it_cannot_judge_industries(db_session, seed, llm, broken_neo4j):
    r = await ask(
        db_session, seed.users["advisor_li"], "该客户的持仓集中在哪些行业", customer_id=seed.customer_a, graph_client=broken_neo4j
    )
    assert "neo4j" in r.degraded
    assert NO_GRAPH_NOTICE in generated(llm)[0]  # 提示词要求原样告知
    held = (await db_session.scalars(
        select(func.count()).select_from(FinHoldings).where(
            FinHoldings.customer_id == seed.customer_a, FinHoldings.status == "持有中"
        )
    )).one()
    assert r.to_data()["industry_distribution"] == [] and len(r.to_data()["holdings"]) == held  # 持仓仍来自 MySQL
    assert any(c["tool"] == "graph_industry_distribution" and c["status"] == "error" for c in r.tool_calls)


async def test_recommend_without_graph_still_filters_and_flags_degradation(db_session, seed, llm, broken_neo4j):
    r = await ask(
        db_session, seed.users["advisor_zhou"], "帮客户推荐几款产品", customer_id=seed.customer_b, graph_client=broken_neo4j
    )
    recs = r.to_data()["recommendations"]
    assert "neo4j" in r.degraded and {x["risk_level"] for x in recs} == {"R1"}
    assert "图谱服务不可用" in generated(llm)[0]


async def test_compare_without_graph_flags_degradation(db_session, seed, llm, broken_neo4j):
    r = await ask(db_session, seed.users["admin"], "张晓明和陈秀兰有什么共同持仓", graph_client=broken_neo4j)
    assert "neo4j" in r.degraded and r.to_data()["common_holdings"] is None
    assert NO_GRAPH_NOTICE in generated(llm)[0]


# -- 脱敏与归档 ----------------------------------------------------------------------
async def test_names_are_masked_before_reaching_llm(db_session, seed, llm, graph_client):
    real = seed.users["chenxiulan"].real_name
    r = await ask(db_session, seed.users["advisor_zhou"], f"帮{real}推荐几款产品", customer_id=seed.customer_b)
    sent = all_sent(llm)
    assert real not in sent and "<CUST_" in sent
    assert seed.users["chenxiulan"].phone not in sent and seed.users["chenxiulan"].id_card not in sent
    assert r.reply  # 回复里的占位符由客户端还原


async def test_compare_prompt_masks_both_customer_names(db_session, seed, llm, graph_client):
    await ask(db_session, seed.users["admin"], "张晓明和陈秀兰有什么共同持仓")
    sent = all_sent(llm)
    assert seed.users["wangjianguo"].real_name not in sent and seed.users["chenxiulan"].real_name not in sent
    assert "<CUST_1>" in sent and "<CUST_2>" in sent


async def test_turns_are_archived_under_advisor_label(db_session, seed, llm, graph_client):
    sid = new_sid()
    await ask(db_session, seed.users["advisor_zhou"], "帮客户推荐几款产品", customer_id=seed.customer_b, sid=sid)
    rows = (await db_session.scalars(select(ConversationArchive).where(ConversationArchive.session_id == sid).order_by(ConversationArchive.id))).all()
    assert [(r.role, r.agent_type) for r in rows] == [("user", "投顾"), ("assistant", "投顾")]
    assert rows[1].intent == "产品推荐" and rows[1].customer_id == seed.customer_b


# -- 流式与 LLM 故障 -------------------------------------------------------------------
async def test_stream_mode_returns_same_structure(db_session, seed, llm, graph_client):
    r = await ask(db_session, seed.users["advisor_zhou"], "帮客户推荐几款产品", customer_id=seed.customer_b, stream=True)
    assert r.intent == "产品推荐" and r.reply == llm.main.answer([])
    assert {x["risk_level"] for x in r.to_data()["recommendations"]} == {"R1"}


async def test_llm_down_returns_fallback_data(db_session, seed, llm, graph_client):
    llm.main.fail = None
    llm.backup.fail = None
    with pytest.raises(LLMUnavailableError) as exc:
        await ask(db_session, seed.users["advisor_zhou"], "帮客户推荐几款产品", customer_id=seed.customer_b)
    assert exc.value.data["fallback"] is True and exc.value.data["reply"] == FALLBACK_TEXT
