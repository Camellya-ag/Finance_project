"""图谱服务（API 2.10，FR-401、FR-402；行业集中度供 D5 投顾使用）。

- get_stats：6 类节点、6 类关系的计数和合计，数字直接来自图库的 Cypher 计数，不缓存。
- get_visualization：某客户的四层子图（客户 → 持有的产品 → 产品所属行业 → 行业所在市场）。
  客户姓名在导入时已脱敏，这里不会再出现明文。授权在路由层做（权限码 graph.view + 对象级），
  本函数只负责查询。图库没有该客户时返回 404。
- industry_concentration：按"市值 × 行业权重"算行业占比（表设计第六节，不是 SUM(expected_return)），
  各行业占比合计恰好 100.00：先按两位小数取整，差额按最大余数法补到余数最大的行业上。
- 图库不可用时抛 GraphUnavailableError（HTTP 500，"图谱服务不可用，无法判断行业穿透"）。
"""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from typing import Any

from app.ai.tools.neo4j_tool import NODE_LABELS, REL_TYPES, Neo4jClient
from app.core.exceptions import NotFoundError

_NODE_COUNT = (
    "MATCH (n) WHERE any(l IN labels(n) WHERE l IN $labels) "
    "UNWIND [l IN labels(n) WHERE l IN $labels] AS label RETURN label AS name, count(*) AS c"
)
_REL_COUNT = "MATCH ()-[r]->() WHERE type(r) IN $types RETURN type(r) AS name, count(*) AS c"

_VIS = """
MATCH (c:Customer {customer_id: $cid})
OPTIONAL MATCH (c)-[:INVESTS_IN]->(p:Product)
OPTIONAL MATCH (p)-[b:BELONGS_TO]->(i:Industry)
OPTIONAL MATCH (i)-[:LOCATED_IN]->(m:Market)
RETURN c.name AS cname, p.product_id AS pid, p.product_name AS pname,
       i.industry_code AS icode, i.industry_name AS iname, b.weight AS weight,
       m.market_code AS mcode, m.market_name AS mname
ORDER BY pid, icode
"""

# 表设计第六节的算法：市值乘行业权重，再按行业汇总
_INDUSTRY_VALUE = """
MATCH (c:Customer {customer_id: $cid})-[h:INVESTS_IN]->(p:Product)-[b:BELONGS_TO]->(i:Industry)
WITH i, SUM(h.current_value * b.weight) AS v
RETURN i.industry_code AS industry_code, i.industry_name AS industry, v AS value
ORDER BY v DESC, industry_code
"""


async def get_stats(client: Neo4jClient) -> dict[str, Any]:
    nodes = {label: 0 for label in NODE_LABELS}
    rels = {rel: 0 for rel in REL_TYPES}
    for row in await client.read(_NODE_COUNT, labels=list(NODE_LABELS)):
        nodes[row["name"]] = row["c"]
    for row in await client.read(_REL_COUNT, types=list(REL_TYPES)):
        rels[row["name"]] = row["c"]
    return {
        "nodes": nodes,
        "relationships": rels,
        "total_nodes": sum(nodes.values()),
        "total_relationships": sum(rels.values()),
    }


async def get_visualization(client: Neo4jClient, customer_id: int) -> dict[str, Any]:
    rows = await client.read(_VIS, cid=customer_id)
    if not rows:
        raise NotFoundError("图谱中没有该客户")

    nodes: dict[str, dict[str, str]] = {}
    edges: dict[tuple[str, str, str], dict[str, Any]] = {}

    def node(node_id: str, label: str, type_: str) -> str:
        nodes.setdefault(node_id, {"id": node_id, "label": label, "type": type_})
        return node_id

    def edge(src: str, dst: str, type_: str, **extra: Any) -> None:
        edges.setdefault((src, dst, type_), {"source": src, "target": dst, "type": type_, **extra})

    cid = node(f"c-{customer_id}", rows[0]["cname"] or "", "Customer")
    for r in rows:
        if r["pid"] is None:
            continue
        pid = node(f"p-{r['pid']}", r["pname"], "Product")
        edge(cid, pid, "INVESTS_IN")
        if r["icode"] is None:
            continue
        iid = node(f"i-{r['icode']}", r["iname"], "Industry")
        edge(pid, iid, "BELONGS_TO", weight=r["weight"])
        if r["mcode"] is not None:
            mid = node(f"m-{r['mcode']}", r["mname"], "Market")
            edge(iid, mid, "LOCATED_IN")
    return {"nodes": list(nodes.values()), "edges": list(edges.values())}


def _to_percentages(values: list[Decimal]) -> list[Decimal]:
    """把一组非负数换成合计恰好为 100.00 的两位小数百分比（最大余数法）。"""
    total = sum(values)
    if total <= 0:
        return [Decimal("0.00")] * len(values)
    exact = [v / total * 100 for v in values]
    floors = [e.quantize(Decimal("0.01"), rounding=ROUND_DOWN) for e in exact]
    missing = int((Decimal(100) - sum(floors)) / Decimal("0.01"))
    order = sorted(range(len(values)), key=lambda i: exact[i] - floors[i], reverse=True)
    for i in order[:missing]:
        floors[i] += Decimal("0.01")
    return floors


async def industry_concentration(client: Neo4jClient, customer_id: int) -> list[dict[str, Any]]:
    """客户持仓的行业集中度，按占比从高到低。没有持仓或持仓没有行业时返回空列表。

    每项：industry_code、industry、value（行业市值，元）、ratio（占比，%，两位小数）。
    占比合计恰好 100.00（持仓非空时）。
    """
    rows = await client.read(_INDUSTRY_VALUE, cid=customer_id)
    rows = [r for r in rows if r["value"] and r["value"] > 0]
    ratios = _to_percentages([Decimal(str(r["value"])) for r in rows])
    return [
        {
            "industry_code": r["industry_code"],
            "industry": r["industry"],
            "value": round(float(r["value"]), 2),
            "ratio": float(ratio),
        }
        for r, ratio in zip(rows, ratios, strict=True)
    ]
