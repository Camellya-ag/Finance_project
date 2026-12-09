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


# ---------------------------------------------------------------------------
# D5：图谱工具与 GraphRAG 用的只读查询（不改上面的函数）。
# 图库不可用时同样抛 GraphUnavailableError；这里不做适当性判断，SUITABLE_FOR 只用于展示。
# ---------------------------------------------------------------------------
_CUSTOMER_HOLDINGS = """
MATCH (c:Customer {customer_id: $cid})-[h:INVESTS_IN]->(p:Product)
OPTIONAL MATCH (p)-[b:BELONGS_TO]->(i:Industry)
OPTIONAL MATCH (i)-[:LOCATED_IN]->(m:Market)
RETURN p.product_id AS product_id, p.product_name AS product_name, p.risk_level AS risk_level,
       h.current_value AS current_value,
       i.industry_code AS industry_code, i.industry_name AS industry, b.weight AS weight,
       m.market_code AS market_code, m.market_name AS market
ORDER BY p.product_id, i.industry_code
"""

_PRODUCT_INDUSTRIES = """
MATCH (p:Product) WHERE p.product_id IN $pids
OPTIONAL MATCH (p)-[b:BELONGS_TO]->(i:Industry)
OPTIONAL MATCH (i)-[:LOCATED_IN]->(m:Market)
OPTIONAL MATCH (p)-[:MANAGED_BY]->(f:FundManager)
RETURN p.product_id AS product_id, p.product_name AS product_name, p.risk_level AS risk_level,
       i.industry_code AS industry_code, i.industry_name AS industry, b.weight AS weight,
       m.market_code AS market_code, m.market_name AS market,
       f.manager_id AS manager_id, f.name AS manager
ORDER BY p.product_id, b.weight DESC, i.industry_code
"""

_SUITABLE_FOR_CUSTOMER = """
MATCH (c:Customer {customer_id: $cid})-[:HAS_RISK_LEVEL]->(r:RiskLevel)<-[:SUITABLE_FOR]-(p:Product)
RETURN r.level_code AS level_code, p.product_id AS product_id, p.product_name AS product_name,
       p.risk_level AS risk_level
ORDER BY p.product_id
"""

_COMMON_HOLDINGS = """
MATCH (a:Customer {customer_id: $a})-[ha:INVESTS_IN]->(p:Product)<-[hb:INVESTS_IN]-(b:Customer {customer_id: $b})
RETURN p.product_id AS product_id, p.product_name AS product_name, p.risk_level AS risk_level,
       ha.current_value AS a_value, hb.current_value AS b_value
ORDER BY p.product_id
"""

# 与某位客户有共同持仓的其他客户（按客户聚合，列出共同持有的产品名）
_CO_HOLDERS = """
MATCH (a:Customer {customer_id: $cid})-[:INVESTS_IN]->(p:Product)<-[:INVESTS_IN]-(b:Customer)
WHERE b.customer_id <> $cid
RETURN b.customer_id AS customer_id, collect(DISTINCT p.product_name) AS products
ORDER BY size(products) DESC, b.customer_id
"""

_MANAGER_PRODUCTS = """
MATCH (f:FundManager) WHERE f.manager_id = $key OR f.name = $key
MATCH (p:Product)-[:MANAGED_BY]->(f)
RETURN f.manager_id AS manager_id, f.name AS manager, p.product_id AS product_id,
       p.product_name AS product_name, p.risk_level AS risk_level
ORDER BY p.product_id
"""

_INDUSTRY_PRODUCTS = """
MATCH (i:Industry) WHERE i.industry_code = $key OR i.industry_name = $key
MATCH (p:Product)-[b:BELONGS_TO]->(i)
OPTIONAL MATCH (i)-[:LOCATED_IN]->(m:Market)
RETURN i.industry_code AS industry_code, i.industry_name AS industry, m.market_name AS market,
       p.product_id AS product_id, p.product_name AS product_name, p.risk_level AS risk_level, b.weight AS weight
ORDER BY b.weight DESC, p.product_id
"""

_ENTITY_DICTIONARY = """
MATCH (i:Industry) RETURN 'industry' AS kind, i.industry_code AS code, i.industry_name AS name
UNION ALL
MATCH (f:FundManager) RETURN 'manager' AS kind, f.manager_id AS code, f.name AS name
"""


def _industry_item(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "industry_code": r["industry_code"],
        "industry": r["industry"],
        "weight": r["weight"],
        "market_code": r["market_code"],
        "market": r["market"],
    }


async def customer_holdings(client: Neo4jClient, customer_id: int) -> list[dict[str, Any]]:
    """客户持仓穿透：持有的产品 → 所属行业（带权重）→ 行业所在市场。每个产品一项，industries 为列表。"""
    out: dict[int, dict[str, Any]] = {}
    for r in await client.read(_CUSTOMER_HOLDINGS, cid=customer_id):
        item = out.setdefault(
            r["product_id"],
            {
                "product_id": r["product_id"],
                "product_name": r["product_name"],
                "risk_level": r["risk_level"],
                "current_value": r["current_value"],
                "industries": [],
            },
        )
        if r["industry_code"] is not None:
            item["industries"].append(_industry_item(r))
    return list(out.values())


async def product_industries(client: Neo4jClient, product_ids: list[int]) -> dict[int, dict[str, Any]]:
    """产品 → 行业（带权重）→ 市场，以及基金经理。没有查到的产品不在返回里。"""
    out: dict[int, dict[str, Any]] = {}
    for r in await client.read(_PRODUCT_INDUSTRIES, pids=list(product_ids)):
        item = out.setdefault(
            r["product_id"],
            {
                "product_id": r["product_id"],
                "product_name": r["product_name"],
                "risk_level": r["risk_level"],
                "manager_id": r["manager_id"],
                "manager": r["manager"],
                "industries": [],
            },
        )
        if r["industry_code"] is not None:
            item["industries"].append(_industry_item(r))
    return out


async def suitable_products_for_customer(client: Neo4jClient, customer_id: int) -> list[dict[str, Any]]:
    """图谱里 客户 → 风险等级 ← SUITABLE_FOR ← 产品。只用于展示，推荐和下单的适当性判断不看它（架构 4.1）。"""
    return await client.read(_SUITABLE_FOR_CUSTOMER, cid=customer_id)


async def common_holdings(client: Neo4jClient, customer_a: int, customer_b: int) -> list[dict[str, Any]]:
    return await client.read(_COMMON_HOLDINGS, a=customer_a, b=customer_b)


async def co_holders(client: Neo4jClient, customer_id: int) -> list[dict[str, Any]]:
    """与某位客户有共同持仓的其他客户：customer_id 加共同持有的产品名列表，按共同产品数从多到少。

    只返回客户编号和产品名（图谱里客户姓名已脱敏）；姓名和授权过滤由调用方负责。
    """
    return await client.read(_CO_HOLDERS, cid=customer_id)


async def manager_products(client: Neo4jClient, manager: str) -> list[dict[str, Any]]:
    """某位基金经理（编号或姓名）管理的全部产品。"""
    return await client.read(_MANAGER_PRODUCTS, key=manager)


async def industry_products(client: Neo4jClient, industry: str) -> list[dict[str, Any]]:
    """某个行业（编码或名称）覆盖的产品，按行业权重从高到低。"""
    return await client.read(_INDUSTRY_PRODUCTS, key=industry)


async def entity_dictionary(client: Neo4jClient) -> dict[str, list[dict[str, str]]]:
    """GraphRAG 实体识别用的词典：行业和基金经理（客户、产品的名称从 MySQL 取）。"""
    out: dict[str, list[dict[str, str]]] = {"industry": [], "manager": []}
    for r in await client.read(_ENTITY_DICTIONARY):
        out[r["kind"]].append({"code": r["code"], "name": r["name"]})
    return out
