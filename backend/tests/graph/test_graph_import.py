# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""图谱导入（scripts/import_graph.py）与统计：节点和关系计数、脱敏、适当性展示关系。

需要真实 Neo4j 和已提交的种子数据；Neo4j 连不上时 skip（见 conftest）。
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.ai.tools.neo4j_tool import NODE_LABELS, REL_TYPES
from app.core.database import get_sessionmaker
from app.model.entities import FinHoldings, FinProduct, SysUser
from app.model.enums import CUSTOMER_RISK_CODES, risk_rank
from app.service import graph as graph_svc
from app.service.suitability import get_matrix
from scripts.import_graph import import_graph

pytestmark = pytest.mark.db


async def _cypher_count(client, query: str) -> int:
    return (await client.read(query))[0]["c"]


async def test_import_counts_match_cypher_and_stats(graph_client, imported_graph):
    stats = await graph_svc.get_stats(graph_client)
    # 与手写 Cypher 逐类对照
    for label in NODE_LABELS:
        assert stats["nodes"][label] == await _cypher_count(graph_client, f"MATCH (n:{label}) RETURN count(n) AS c")
        assert stats["nodes"][label] == len(imported_graph.nodes[label])
    for rel in REL_TYPES:
        assert stats["relationships"][rel] == await _cypher_count(
            graph_client, f"MATCH ()-[r:{rel}]->() RETURN count(r) AS c"
        )
        assert stats["relationships"][rel] == len(imported_graph.rels[rel])
    assert stats["total_nodes"] == sum(stats["nodes"].values()) > 100
    assert stats["total_relationships"] == sum(stats["relationships"].values()) > 200
    # 6 类节点、6 类关系各至少 1 个（FR-401）
    assert all(v >= 1 for v in stats["nodes"].values())
    assert all(v >= 1 for v in stats["relationships"].values())
    # 规模：行业 12、市场 4、基金经理 15、风险等级 5
    assert (stats["nodes"]["Industry"], stats["nodes"]["Market"]) == (12, 4)
    assert (stats["nodes"]["FundManager"], stats["nodes"]["RiskLevel"]) == (15, 5)
    assert stats["relationships"]["LOCATED_IN"] == 12


async def test_import_matches_mysql(graph_client, imported_graph):
    async with get_sessionmaker()() as session:
        n_customers = await session.scalar(
            select(func.count()).select_from(SysUser).where(SysUser.user_type == "CUSTOMER")
        )
        n_products = await session.scalar(select(func.count()).select_from(FinProduct))
        n_holding = await session.scalar(
            select(func.count()).select_from(FinHoldings).where(FinHoldings.status == "持有中")
        )
        n_funds = await session.scalar(
            select(func.count()).select_from(FinProduct).where(FinProduct.fund_manager.is_not(None))
        )
    stats = await graph_svc.get_stats(graph_client)
    assert stats["nodes"]["Customer"] == n_customers
    assert stats["nodes"]["Product"] == n_products
    assert stats["relationships"]["INVESTS_IN"] == n_holding  # 只导"持有中"
    assert stats["relationships"]["MANAGED_BY"] == n_funds  # 只有基金类产品


async def test_import_is_repeatable(graph_client, imported_graph):
    before = await graph_svc.get_stats(graph_client)
    async with get_sessionmaker()() as session:
        await import_graph(session, graph_client)
    assert await graph_svc.get_stats(graph_client) == before


async def test_customer_names_are_masked_and_no_pii(graph_client, imported_graph):
    rows = await graph_client.read("MATCH (c:Customer) RETURN c")
    assert rows
    async with get_sessionmaker()() as session:
        real = {
            n for (n,) in (await session.execute(select(SysUser.real_name).where(SysUser.user_type == "CUSTOMER"))).all()
        }
    for r in rows:
        props = r["c"]
        assert props["name"] not in real and "*" in props["name"]
        assert set(props) <= {"customer_id", "name", "level", "risk_level", "total_assets"}
    # 证件号、手机号、银行卡号不进图谱
    leaked = await graph_client.read(
        "MATCH (n) WHERE any(k IN keys(n) WHERE k IN ['id_card', 'phone', 'bank_card']) RETURN count(n) AS c"
    )
    assert leaked[0]["c"] == 0


async def test_suitable_for_follows_matrix(graph_client, imported_graph):
    matrix = get_matrix()
    rows = await graph_client.read(
        "MATCH (p:Product) OPTIONAL MATCH (p)-[:SUITABLE_FOR]->(l:RiskLevel) "
        "RETURN p.product_code AS code, p.risk_level AS level, collect(l.level_code) AS levels"
    )
    assert len(rows) == 50
    for r in rows:
        expected = {c for c in CUSTOMER_RISK_CODES if risk_rank(r["level"]) <= risk_rank(matrix.max_product_level[c])}
        assert set(r["levels"]) == expected, r["code"]


async def test_belongs_to_weights_sum_to_one(graph_client, imported_graph):
    rows = await graph_client.read(
        "MATCH (p:Product)-[b:BELONGS_TO]->(:Industry) RETURN p.product_code AS code, sum(b.weight) AS w"
    )
    assert len(rows) == 50
    assert all(abs(r["w"] - 1) < 1e-9 for r in rows)
