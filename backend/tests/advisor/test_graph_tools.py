"""图谱工具（FR-403）：4 个工具各 1 个以上用例，结果与手写 Cypher 一致；行业占比合计 100%；图谱不可用的状态。

需要真实 Neo4j 的用例依赖 graph_client，连不上时 skip；不可用的用例用 broken_neo4j，不需要真实 Neo4j。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from decimal import Decimal

import pytest

from app.ai.tools.base import ToolRequest, ToolStatus
from app.ai.tools.graph_tools import (
    GraphCustomerHoldingsTool,
    GraphIndustryDistributionTool,
    GraphProductIndustryTool,
    GraphQueryTool,
    GraphSuitableProductsTool,
    graph_unavailable,
)

pytestmark = pytest.mark.db


def req(tool, **params) -> ToolRequest:
    return ToolRequest(tool.name, params, caller_agent="advisor", trace_id="trace-t")


async def holdings_cypher(client, cid: int):
    return await client.read(
        "MATCH (c:Customer {customer_id:$c})-[h:INVESTS_IN]->(p:Product) RETURN p.product_id AS pid ORDER BY pid", c=cid
    )


# -- 工具 1：客户持仓 ---------------------------------------------------------------
async def test_customer_holdings_matches_cypher_and_reaches_market(graph_client, seed):
    resp = await GraphCustomerHoldingsTool().run(req(GraphCustomerHoldingsTool, customer_id=seed.customer_a))
    assert resp.status == ToolStatus.SUCCESS and resp.execution_time_ms >= 0
    assert sorted(h["product_id"] for h in resp.result) == [r["pid"] for r in await holdings_cypher(graph_client, seed.customer_a)]
    # 手写 Cypher：持仓穿透到市场（客户 → 产品 → 行业 → 市场）
    expected = {
        r["m"]
        for r in await graph_client.read(
            "MATCH (c:Customer {customer_id:$c})-[:INVESTS_IN]->(:Product)-[:BELONGS_TO]->(:Industry)-[:LOCATED_IN]->(m:Market) RETURN DISTINCT m.market_name AS m",
            c=seed.customer_a,
        )
    }
    got = {i["market"] for h in resp.result for i in h["industries"] if i["market"]}
    assert got == expected and got


async def test_customer_holdings_empty_for_customer_without_holdings(graph_client):
    resp = await GraphCustomerHoldingsTool().run(req(GraphCustomerHoldingsTool, customer_id=999_999_999))
    assert resp.status == ToolStatus.SUCCESS and resp.result == []


# -- 工具 2：产品行业 ---------------------------------------------------------------
async def test_product_industry_matches_cypher_and_weights_sum_to_one(graph_client, seed):
    pids = [r["pid"] for r in await holdings_cypher(graph_client, seed.customer_b)]
    resp = await GraphProductIndustryTool().run(req(GraphProductIndustryTool, product_ids=pids))
    assert resp.status == ToolStatus.SUCCESS and set(resp.result) == set(pids)
    for pid, item in resp.result.items():
        cypher = await graph_client.read(
            "MATCH (p:Product {product_id:$p})-[b:BELONGS_TO]->(i:Industry) RETURN i.industry_code AS c, b.weight AS w", p=pid
        )
        assert {i["industry_code"]: i["weight"] for i in item["industries"]} == {r["c"]: r["w"] for r in cypher}
        assert sum(i["weight"] for i in item["industries"]) == pytest.approx(1.0)


# -- 工具 3：适配产品（只展示）---------------------------------------------------------
async def test_suitable_products_follows_graph_relation_for_display(graph_client, seed):
    resp = await GraphSuitableProductsTool().run(req(GraphSuitableProductsTool, customer_id=seed.customer_b))
    assert resp.status == ToolStatus.SUCCESS
    cypher = await graph_client.read(
        "MATCH (:Customer {customer_id:$c})-[:HAS_RISK_LEVEL]->(r:RiskLevel)<-[:SUITABLE_FOR]-(p:Product) RETURN p.product_id AS pid ORDER BY pid",
        c=seed.customer_b,
    )
    assert [r["product_id"] for r in resp.result] == [r["pid"] for r in cypher] and resp.result
    assert {r["level_code"] for r in resp.result} == {"C1"}


# -- 工具 4：行业分布 ---------------------------------------------------------------
async def test_industry_distribution_sums_to_100_for_every_customer_with_holdings(graph_client):
    cids = [r["c"] for r in await graph_client.read("MATCH (c:Customer)-[:INVESTS_IN]->() RETURN DISTINCT c.customer_id AS c")]
    assert len(cids) >= 20
    for cid in cids:
        resp = await GraphIndustryDistributionTool().run(req(GraphIndustryDistributionTool, customer_id=cid))
        assert resp.status == ToolStatus.SUCCESS
        total = sum(Decimal(str(d["ratio"])) for d in resp.result)
        assert total == Decimal("100.00"), (cid, total)


async def test_industry_distribution_matches_hand_written_cypher(graph_client, seed):
    resp = await GraphIndustryDistributionTool().run(req(GraphIndustryDistributionTool, customer_id=seed.customer_a))
    rows = await graph_client.read(
        "MATCH (:Customer {customer_id:$c})-[h:INVESTS_IN]->(:Product)-[b:BELONGS_TO]->(i:Industry) "
        "RETURN i.industry_code AS code, sum(h.current_value * b.weight) AS v",
        c=seed.customer_a,
    )
    total = sum(r["v"] for r in rows)
    expected = {r["code"]: r["v"] / total * 100 for r in rows}
    assert {d["industry_code"] for d in resp.result} == set(expected)
    for d in resp.result:
        assert d["ratio"] == pytest.approx(expected[d["industry_code"]], abs=0.011)  # 最大余数法补差额，最多差 0.01


# -- 通用查询 -----------------------------------------------------------------------
async def test_graph_query_common_holdings_matches_cypher(graph_client, db_session, seed):
    # 王建国与陈秀兰没有共同持仓（OQ-50 后改用张晓明与陈秀兰）
    zxm = seed.users["zhangxiaoming"].id
    resp = await GraphQueryTool().run(req(GraphQueryTool, query="common_holdings", a=zxm, b=seed.customer_b))
    cypher = await graph_client.read(
        "MATCH (:Customer {customer_id:$a})-[:INVESTS_IN]->(p:Product)<-[:INVESTS_IN]-(:Customer {customer_id:$b}) RETURN p.product_name AS n",
        a=zxm,
        b=seed.customer_b,
    )
    assert [r["product_name"] for r in resp.result] == [r["n"] for r in cypher] and resp.result


async def test_graph_query_manager_and_industry_products(graph_client):
    managers = await graph_client.read(
        "MATCH (f:FundManager)<-[:MANAGED_BY]-(p:Product) WITH f, count(p) AS k WHERE k > 1 RETURN f.name AS n, k LIMIT 1"
    )
    resp = await GraphQueryTool().run(req(GraphQueryTool, query="manager_products", manager=managers[0]["n"]))
    assert len(resp.result) == managers[0]["k"]
    industry = (await graph_client.read("MATCH (i:Industry)<-[:BELONGS_TO]-(:Product) RETURN i.industry_code AS c LIMIT 1"))[0]["c"]
    resp = await GraphQueryTool().run(req(GraphQueryTool, query="industry_products", industry=industry))
    n = (await graph_client.read("MATCH (:Industry {industry_code:$c})<-[:BELONGS_TO]-(p) RETURN count(p) AS n", c=industry))[0]["n"]
    assert len(resp.result) == n > 0


# -- 协议与降级 ---------------------------------------------------------------------
async def test_invalid_parameters_are_errors_not_graph_outage(graph_client):
    for tool, params in (
        (GraphCustomerHoldingsTool(), {"customer_id": "abc"}),
        (GraphCustomerHoldingsTool(), {}),
        (GraphProductIndustryTool(), {"product_ids": []}),
        (GraphQueryTool(), {"query": "drop_everything"}),
        (GraphQueryTool(), {"query": "manager_products", "manager": " "}),
    ):
        resp = await tool.run(ToolRequest(tool.name, params))
        assert resp.status == ToolStatus.ERROR and resp.error == "BadRequestError"
        assert not graph_unavailable(resp)


@pytest.mark.parametrize(
    ("tool_cls", "params"),
    [
        (GraphCustomerHoldingsTool, {"customer_id": 1}),
        (GraphProductIndustryTool, {"product_ids": [1]}),
        (GraphSuitableProductsTool, {"customer_id": 1}),
        (GraphIndustryDistributionTool, {"customer_id": 1}),
        (GraphQueryTool, {"query": "manager_products", "manager": "x"}),
    ],
)
async def test_unavailable_graph_is_reported_not_swallowed(broken_neo4j, tool_cls, params):
    tool = tool_cls(broken_neo4j)
    resp = await tool.run(ToolRequest(tool.name, params))
    assert resp.status == ToolStatus.ERROR and resp.result is None
    assert graph_unavailable(resp)
    assert resp.to_call_record(tool.name) == {"tool": tool.name, "status": "error", "execution_time_ms": resp.execution_time_ms}
