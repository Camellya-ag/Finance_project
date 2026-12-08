# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""图谱接口（API 2.10）：统计与客户可视化的权限、返回结构，以及 Neo4j 不可用时的 500。

用已提交的种子账号登录（口令 Test@1234）：advisor_li / advisor_zhou 两位理财顾问、manager_sun 客户经理、
risk_qian 风控专员、admin 管理员、chenxiulan 客户。需要真实 Neo4j 的用例在连不上时 skip。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.ai.tools.neo4j_tool import NODE_LABELS, REL_TYPES
from tests.conftest import login

pytestmark = pytest.mark.db


async def _headers(client, username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {await login(client, username)}"}


async def _customer_of(db_session, advisor_username: str) -> int:
    """某位理财顾问名下、有持有中持仓的一位客户。"""
    row = (
        await db_session.execute(
            text(
                "select p.customer_id from fin_customer_profile p join sys_user a on a.id = p.advisor_id "
                "where a.username = :u and exists (select 1 from fin_holdings h where h.customer_id = p.customer_id "
                "and h.status = '持有中') order by p.customer_id limit 1"
            ),
            {"u": advisor_username},
        )
    ).first()
    assert row is not None, f"{advisor_username} 名下没有有持仓的客户，请先运行 scripts/seed_data.py"
    return row[0]


async def test_stats_api_matches_cypher(client, redis_clean, graph_client, imported_graph):
    resp = await client.get("/api/graph/stats", headers=await _headers(client, "admin"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["code"] == 200 and body["trace_id"]
    data = body["data"]
    for label in NODE_LABELS:
        direct = (await graph_client.read(f"MATCH (n:{label}) RETURN count(n) AS c"))[0]["c"]
        assert data["nodes"][label] == direct
    for rel in REL_TYPES:
        direct = (await graph_client.read(f"MATCH ()-[r:{rel}]->() RETURN count(r) AS c"))[0]["c"]
        assert data["relationships"][rel] == direct
    assert data["total_nodes"] > 100 and data["total_relationships"] > 200
    assert data["total_nodes"] == len(sum(imported_graph.nodes.values(), []))
    assert data["total_relationships"] == len(sum(imported_graph.rels.values(), []))


@pytest.mark.parametrize(
    ("username", "status"),
    [
        ("advisor_li", 200),
        ("manager_sun", 200),
        ("risk_qian", 200),
        ("admin", 200),
        ("chenxiulan", 403),
    ],
)
async def test_stats_permission(client, redis_clean, graph_client, imported_graph, username, status):
    resp = await client.get("/api/graph/stats", headers=await _headers(client, username))
    assert resp.status_code == status, resp.text
    if status == 403:
        assert resp.json()["code"] == 403


async def test_stats_requires_login(client):
    assert (await client.get("/api/graph/stats")).status_code == 401


async def test_visualization_advisor_own_customer(client, redis_clean, db_session, graph_client, imported_graph):
    cid = await _customer_of(db_session, "advisor_li")
    resp = await client.get(f"/api/graph/visualization/{cid}", headers=await _headers(client, "advisor_li"))
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    nodes = {n["id"]: n for n in data["nodes"]}
    assert nodes[f"c-{cid}"]["type"] == "Customer" and "*" in nodes[f"c-{cid}"]["label"]
    # 四层：客户、产品、行业、市场；每条边的两端都在节点里
    assert {n["type"] for n in nodes.values()} == {"Customer", "Product", "Industry", "Market"}
    assert all(e["source"] in nodes and e["target"] in nodes for e in data["edges"])
    assert {e["type"] for e in data["edges"]} == {"INVESTS_IN", "BELONGS_TO", "LOCATED_IN"}
    # 持有的产品数 = 库里"持有中"的持仓数
    held = (
        await db_session.execute(
            text("select count(*) from fin_holdings where customer_id = :c and status = '持有中'"), {"c": cid}
        )
    ).scalar()
    assert sum(1 for e in data["edges"] if e["type"] == "INVESTS_IN") == held
    assert all(set(e) <= {"source", "target", "type", "weight"} for e in data["edges"])


async def test_visualization_advisor_other_customer_forbidden(client, redis_clean, db_session, graph_client, imported_graph):
    other = await _customer_of(db_session, "advisor_zhou")
    resp = await client.get(f"/api/graph/visualization/{other}", headers=await _headers(client, "advisor_li"))
    assert resp.status_code == 403
    assert resp.json()["code"] == 403 and resp.json()["message"] == "不允许执行该操作"


async def test_visualization_other_roles(client, redis_clean, db_session, graph_client, imported_graph):
    cid = await _customer_of(db_session, "advisor_li")
    for username, status in (("risk_qian", 200), ("admin", 200), ("manager_sun", 403), ("chenxiulan", 403)):
        resp = await client.get(f"/api/graph/visualization/{cid}", headers=await _headers(client, username))
        assert resp.status_code == status, (username, resp.text)


async def test_visualization_customer_cannot_view_self(client, redis_clean, db_session, graph_client, imported_graph):
    own = (await db_session.execute(text("select id from sys_user where username = 'customer_b'"))).scalar()
    resp = await client.get(f"/api/graph/visualization/{own}", headers=await _headers(client, "chenxiulan"))
    assert resp.status_code == 403


async def test_visualization_unknown_customer(client, redis_clean, graph_client, imported_graph):
    resp = await client.get("/api/graph/visualization/99999999", headers=await _headers(client, "admin"))
    assert resp.status_code == 404
    # 非名下一律 403，不泄露客户是否存在
    resp = await client.get("/api/graph/visualization/99999999", headers=await _headers(client, "advisor_li"))
    assert resp.status_code == 403
    assert (await client.get("/api/graph/visualization/0", headers=await _headers(client, "admin"))).status_code == 400


async def test_graph_unavailable_returns_500(broken_graph_client, redis_clean, db_session):
    cid = await _customer_of(db_session, "advisor_li")
    headers = await _headers(broken_graph_client, "admin")
    for path in ("/api/graph/stats", f"/api/graph/visualization/{cid}"):
        resp = await broken_graph_client.get(path, headers=headers)
        assert resp.status_code == 500, resp.text
        body = resp.json()
        assert body["code"] == 500 and body["message"] == "图谱服务不可用，无法判断行业穿透"
        assert "127.0.0.1" not in resp.text and "wrong" not in resp.text  # 不泄露地址和口令
