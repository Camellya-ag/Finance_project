"""GraphRAG（FR-404）：实体识别、多跳查询、融合排序（权重可配置）、Neo4j 不可用的降级。

同名消歧用例在测试里自建第二位"王建国"（wjg_twin fixture，回滚不外泄）——OQ-50 删除种子重名客户后不再依赖种子。
需要真实 Neo4j 的用例依赖 graph_client，连不上时 skip；降级用例用 broken_neo4j。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import func, select

from app.ai.agents.advisor import AdvisorAgent
from app.ai.rag.contract import RetrievalResult
from app.core.exceptions import ForbiddenError
from app.core.security.principal import principal_from_user
from app.model.entities import FinCustomerProfile, SysUser
from app.service import graph_rag as gr
from app.service.graph_rag import GRAPH_UNAVAILABLE_NOTICE, GraphRAG, recognize_entities
from app.service.ranking import GraphRagWeights, get_weights
from tests.chat.conftest import make_hit

pytestmark = pytest.mark.db


def use_weights(monkeypatch, vector: float, graph: float):
    base = get_weights()
    patched = replace(base, graph_rag=replace(base.graph_rag, vector_weight=vector, graph_weight=graph))
    monkeypatch.setattr(gr, "get_weights", lambda: patched)


# -- 实体识别 -----------------------------------------------------------------------
async def test_recognize_customers_product_and_manager(db_session, seed, broken_neo4j):
    e = await recognize_entities(
        db_session, "王建国和陈秀兰都买过稳健增利债券A吗，它的基金经理李明哲还管什么", client=broken_neo4j
    )
    assert sorted(c.id for c in e.customers) == sorted([seed.customer_a, seed.customer_b])
    assert [p.name for p in e.products] == ["XX稳健增利债券A"]  # 省略 XX 前缀也认得，且 A 不会误中 C
    assert e.managers == ["李明哲"]


async def test_longest_product_name_wins_over_shorter(db_session, seed, broken_neo4j):
    e = await recognize_entities(db_session, "稳健增利债券C和稳健增利债券A有什么区别", client=broken_neo4j)
    assert sorted(p.name for p in e.products) == ["XX稳健增利债券A", "XX稳健增利债券C"]


async def test_same_name_customers_are_ambiguous_unless_hinted(db_session, seed, wjg_twin, broken_neo4j):
    e = await recognize_entities(db_session, "王建国持有哪些产品", client=broken_neo4j)
    assert e.customers == [] and len(e.ambiguous["王建国"]) == 2
    e = await recognize_entities(db_session, "王建国持有哪些产品", hint_customer_ids=(seed.customer_a,), client=broken_neo4j)
    assert [c.id for c in e.customers] == [seed.customer_a] and e.ambiguous == {}


async def test_principal_scope_narrows_same_name_and_rejects_unowned(db_session, seed, wjg_twin, broken_neo4j):
    AdvisorAgent()  # 构造时登记能力上限，via_agent="advisor" 的授权才有依据
    zhou = principal_from_user(seed.users["advisor_zhou"])
    e = await recognize_entities(db_session, "王建国持有哪些产品", principal=zhou, via_agent="advisor", client=broken_neo4j)
    assert [c.id for c in e.customers] == [wjg_twin.id]  # 王建国两位，但周雨桐名下只有自建这一位，不再歧义

    # 找一位不在李明哲名下、且姓名唯一的客户：点名问他必须 403
    li = seed.users["advisor_li"]
    stmt = (
        select(SysUser.real_name)
        .join(FinCustomerProfile, FinCustomerProfile.customer_id == SysUser.id)
        .where(SysUser.user_type == "CUSTOMER", FinCustomerProfile.advisor_id != li.id)
        .group_by(SysUser.real_name)
        .having(func.count() == 1)
    )
    candidates = [n for n in (await db_session.scalars(stmt)).all() if n and len(n) >= 2]
    unique_total = {
        n: c for n, c in (await db_session.execute(select(SysUser.real_name, func.count()).where(SysUser.user_type == "CUSTOMER").group_by(SysUser.real_name))).all()
    }
    name = next(n for n in candidates if unique_total[n] == 1)
    with pytest.raises(ForbiddenError):
        await recognize_entities(
            db_session, f"{name}持有哪些产品", principal=principal_from_user(li), via_agent="advisor", client=broken_neo4j
        )


async def test_industry_names_come_from_graph_dictionary(db_session, graph_client):
    name = (await graph_client.read("MATCH (i:Industry) RETURN i.industry_name AS n ORDER BY n LIMIT 1"))[0]["n"]
    e = await recognize_entities(db_session, f"{name}行业有哪些产品", client=graph_client)
    assert [i["name"] for i in e.industries] == [name]


# -- 多跳查询：结果与手写 Cypher 一致 -----------------------------------------------------
async def test_common_holdings_two_hop_matches_cypher(db_session, seed, graph_client, retriever):
    # 王建国与陈秀兰没有共同持仓（OQ-50 后改用张晓明与陈秀兰，共有 XX短债优选债券A）
    out = await GraphRAG().retrieve(db_session, "张晓明和陈秀兰有没有共同持仓", use_vector=False)
    cypher = await graph_client.read(
        "MATCH (:Customer {customer_id:$a})-[:INVESTS_IN]->(p:Product)<-[:INVESTS_IN]-(:Customer {customer_id:$b}) RETURN p.product_name AS n",
        a=seed.users["zhangxiaoming"].id,
        b=seed.customer_b,
    )
    assert [c["product_name"] for c in out.data["common_holdings"]] == [r["n"] for r in cypher] and cypher
    assert any("共同持仓" in e.text and cypher[0]["n"] in e.text for e in out.evidence)


async def test_holdings_to_industry_to_market_multi_hop(db_session, seed, graph_client, retriever):
    out = await GraphRAG().retrieve(db_session, "王建国的持仓穿透到哪些市场", use_vector=False)
    expected = {
        r["m"]
        for r in await graph_client.read(
            "MATCH (c:Customer {customer_id:$c})-[:INVESTS_IN]->(:Product)-[:BELONGS_TO]->(:Industry)-[:LOCATED_IN]->(m:Market) RETURN DISTINCT m.market_name AS m",
            c=seed.customer_a,
        )
    }
    market_fact = next(e for e in out.evidence if "穿透到的市场" in e.text)
    assert market_fact.hops == 3 and all(m in market_fact.text for m in expected)
    dist = out.data["industry_distribution"][seed.customer_a]
    assert sum(round(d["ratio"] * 100) for d in dist) == 10000  # 合计 100.00%


async def test_manager_other_products_multi_hop(db_session, graph_client, retriever):
    out = await GraphRAG().retrieve(db_session, "稳健增利债券A的基金经理还管理哪些产品", use_vector=False)
    texts = " ".join(e.text for e in out.evidence)
    assert "李明哲" in texts and "XX短债优选债券A" in texts and "XX稳健增利债券C" in texts


async def test_industry_to_products(db_session, graph_client, retriever):
    name, expected = (
        await graph_client.read(
            "MATCH (i:Industry)<-[:BELONGS_TO]-(p:Product) WITH i, collect(p.product_name) AS ps RETURN i.industry_name AS n, ps ORDER BY size(ps) DESC LIMIT 1"
        )
    )[0].values()
    out = await GraphRAG().retrieve(db_session, f"{name}行业包含哪些产品", use_vector=False)
    text = " ".join(e.text for e in out.evidence)
    assert all(p in text for p in expected)


# -- 融合排序（FR-404）-------------------------------------------------------------------
async def test_default_fusion_weights_are_06_and_04(db_session, seed, graph_client, retriever):
    retriever.result = RetrievalResult(hits=[make_hit(score=0.9)])
    out = await GraphRAG().retrieve(db_session, "王建国的持仓穿透到哪些市场")
    vec = next(e for e in out.evidence if e.source == "vector")
    one_hop = next(e for e in out.evidence if e.source == "graph" and e.hops == 1)
    assert vec.score == pytest.approx(0.6 * 0.9) and one_hop.score == pytest.approx(0.4 * 1.0)
    assert [e.score for e in out.evidence] == sorted((e.score for e in out.evidence), reverse=True)


async def test_changing_weights_changes_fusion_order(db_session, seed, graph_client, retriever, monkeypatch):
    """向量片段相似度 0.68：0.6/0.4 时它压过 1 跳图谱事实（0.408 > 0.4），改成 0.5/0.5 后排到图谱事实之后（0.34 < 0.5）。"""
    retriever.result = RetrievalResult(hits=[make_hit(score=0.68)])
    question = "王建国持有哪些产品"
    default = await GraphRAG().retrieve(db_session, question)
    assert default.evidence[0].source == "vector"

    use_weights(monkeypatch, 0.5, 0.5)
    changed = await GraphRAG().retrieve(db_session, question)
    assert changed.evidence[0].source == "graph"
    assert [e.source for e in changed.evidence] != [e.source for e in default.evidence]

    use_weights(monkeypatch, 0.9, 0.1)
    heavy = await GraphRAG().retrieve(db_session, question)
    assert heavy.evidence[0].source == "vector"


async def test_top_k_limits_evidence(db_session, seed, graph_client, retriever, monkeypatch):
    base = get_weights()
    monkeypatch.setattr(gr, "get_weights", lambda: replace(base, graph_rag=GraphRagWeights(0.6, 0.4, 2, 0.2, 0.5)))
    retriever.result = RetrievalResult(hits=[make_hit(score=0.9)])
    out = await GraphRAG().retrieve(db_session, "王建国的持仓穿透到哪些市场")
    assert len(out.evidence) == 2


async def test_keyword_fallback_hit_without_score_uses_configured_default(db_session, seed, broken_neo4j, retriever):
    retriever.result = RetrievalResult(hits=[make_hit(score=None)], degraded=["milvus"])
    out = await GraphRAG(broken_neo4j).retrieve(db_session, "稳健增利债券A是什么产品")
    vec = next(e for e in out.evidence if e.source == "vector")
    assert vec.relevance == get_weights().graph_rag.vector_missing_score
    assert "milvus" in out.degraded  # 向量侧的降级标记一并带出


# -- Neo4j 不可用：不静默 -----------------------------------------------------------------
async def test_graph_unavailable_is_flagged_with_notice_and_vector_still_works(db_session, seed, broken_neo4j, retriever):
    retriever.result = RetrievalResult(hits=[make_hit(score=0.9)])
    out = await GraphRAG(broken_neo4j).retrieve(
        db_session, "王建国持有的产品属于哪些行业", hint_customer_ids=(seed.customer_a,)
    )
    assert "neo4j" in out.degraded
    assert out.notice == GRAPH_UNAVAILABLE_NOTICE == "图谱服务不可用，无法判断行业穿透"
    assert out.graph_facts == 0 and all(e.source == "vector" for e in out.evidence) and out.evidence


async def test_graph_tool_failure_after_dictionary_cached_is_recorded(db_session, seed, broken_neo4j, retriever):
    """词典已缓存、图库随后挂掉：每个图谱工具调用都记 error，回复仍带降级标记。"""
    gr._industry_cache["data"] = []
    out = await GraphRAG(broken_neo4j).retrieve(
        db_session, "王建国持有的产品属于哪些行业", hint_customer_ids=(seed.customer_a,), use_vector=False
    )
    assert "neo4j" in out.degraded and out.notice == GRAPH_UNAVAILABLE_NOTICE
    assert out.tool_calls and all(c["tool"].startswith("graph_") and c["status"] == "error" for c in out.tool_calls)


async def test_graph_unavailable_does_not_turn_into_empty_answer(db_session, seed, broken_neo4j, retriever):
    """没查到不能当成没有：共同持仓查询在图谱不可用时 data 里没有 common_holdings 键。"""
    out = await GraphRAG(broken_neo4j).retrieve(db_session, "张晓明和陈秀兰有没有共同持仓", use_vector=False)
    assert "common_holdings" not in out.data and out.notice
