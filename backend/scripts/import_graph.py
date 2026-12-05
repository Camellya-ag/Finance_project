"""图谱导入（表设计第六节，FR-401）：MySQL + scripts/seed/graph_mock.json → Neo4j。

用法（在 backend/ 下）：
    .venv/Scripts/python.exe scripts/import_graph.py

- MySQL 用应用账号 app_rw 只读；Neo4j 连接读 settings（NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD）。
- 先建约束（IF NOT EXISTS），再在一个事务里清空 6 类节点并整体重建，可重复执行；
  只清自己的 6 个标签，不碰库里别的数据。事务失败时旧图谱原样保留。
- 来源：Customer / HAS_RISK_LEVEL 来自 sys_user、画像、风评；Product 来自 fin_product；
  INVESTS_IN 只导"持有中"的持仓；RiskLevel 固定 C1–C5；行业、市场、基金经理和产品到行业的权重来自 Mock 文件；
  SUITABLE_FOR 按适当性矩阵生成，只用于展示，不参与过滤（架构 4.1）。
- 客户姓名进图谱前按 mask.py 脱敏（只留姓），证件号、手机号、银行卡号不进图谱。
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.ai.tools.neo4j_tool import Neo4jClient, close_neo4j, get_neo4j  # noqa: E402
from app.core.mask import mask_name  # noqa: E402
from app.model.entities import FinCustomerProfile, FinHoldings, FinProduct, FinRiskAssessment, SysUser  # noqa: E402
from app.model.enums import CUSTOMER_RISK_CODES, CUSTOMER_RISK_NAMES, risk_rank  # noqa: E402
from app.service.suitability import get_matrix  # noqa: E402

MOCK_FILE = Path(__file__).resolve().parent / "seed" / "graph_mock.json"

CONSTRAINTS = (
    "CREATE CONSTRAINT customer_id  IF NOT EXISTS FOR (n:Customer)    REQUIRE n.customer_id   IS UNIQUE",
    "CREATE CONSTRAINT product_id   IF NOT EXISTS FOR (n:Product)     REQUIRE n.product_id    IS UNIQUE",
    "CREATE CONSTRAINT level_code   IF NOT EXISTS FOR (n:RiskLevel)   REQUIRE n.level_code    IS UNIQUE",
    "CREATE CONSTRAINT industry     IF NOT EXISTS FOR (n:Industry)    REQUIRE n.industry_code IS UNIQUE",
    "CREATE CONSTRAINT market       IF NOT EXISTS FOR (n:Market)      REQUIRE n.market_code   IS UNIQUE",
    "CREATE CONSTRAINT fund_manager IF NOT EXISTS FOR (n:FundManager) REQUIRE n.manager_id    IS UNIQUE",
)

CLEAR = "MATCH (n:Customer|Product|RiskLevel|Industry|Market|FundManager) DETACH DELETE n"

# 节点：标签 → 唯一键
_NODE_KEYS = {
    "Customer": "customer_id",
    "Product": "product_id",
    "RiskLevel": "level_code",
    "Industry": "industry_code",
    "Market": "market_code",
    "FundManager": "manager_id",
}

# 关系：类型 → (起点标签, 起点键, 终点标签, 终点键, 关系属性)
_REL_SPECS: dict[str, tuple[str, str, str, str, tuple[str, ...]]] = {
    "HAS_RISK_LEVEL": ("Customer", "customer_id", "RiskLevel", "level_code", ("score", "assessment_date")),
    "INVESTS_IN": ("Customer", "customer_id", "Product", "product_id", ("shares", "cost_amount", "current_value")),
    "BELONGS_TO": ("Product", "product_id", "Industry", "industry_code", ("weight",)),
    "MANAGED_BY": ("Product", "product_id", "FundManager", "manager_id", ("since",)),
    "SUITABLE_FOR": ("Product", "product_id", "RiskLevel", "level_code", ()),
    "LOCATED_IN": ("Industry", "industry_code", "Market", "market_code", ()),
}


@dataclass
class GraphData:
    nodes: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {k: [] for k in _NODE_KEYS})
    rels: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {k: [] for k in _REL_SPECS})


def _f(value: Decimal | float | int | None) -> float | None:
    return None if value is None else float(value)


# ---------------------------------------------------------------------------
# Mock 文件
# ---------------------------------------------------------------------------
def load_mock(path: Path = MOCK_FILE) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def validate_mock(mock: dict[str, Any], products: list[FinProduct]) -> None:
    """Mock 与 MySQL 对不上就拒绝导入，不写半个图谱。"""
    market_codes = {m["market_code"] for m in mock["markets"]}
    industry_codes = {i["industry_code"] for i in mock["industries"]}
    if len(market_codes) != len(mock["markets"]) or len(industry_codes) != len(mock["industries"]):
        raise ValueError("Mock 里行业或市场编码重复")
    for i in mock["industries"]:
        if i["market_code"] not in market_codes:
            raise ValueError(f"行业 {i['industry_code']} 指向不存在的市场 {i['market_code']}")

    manager_names = [m["name"] for m in mock["fund_managers"]]
    if len(set(manager_names)) != len(manager_names):
        raise ValueError("Mock 里基金经理重名")
    product_managers = {p.fund_manager for p in products if p.fund_manager}
    if product_managers != set(manager_names):
        raise ValueError(
            "基金经理与 fin_product.fund_manager 不一一对应："
            f"只在产品里 {sorted(product_managers - set(manager_names))}，"
            f"只在 Mock 里 {sorted(set(manager_names) - product_managers)}"
        )

    mapping = mock["product_industries"]
    codes = {p.product_code for p in products}
    if set(mapping) != codes:
        raise ValueError(
            "产品到行业的映射与 fin_product 不一致："
            f"缺 {sorted(codes - set(mapping))}，多 {sorted(set(mapping) - codes)}"
        )
    for code, weights in mapping.items():
        if not set(weights) <= industry_codes:
            raise ValueError(f"{code} 指向不存在的行业")
        if abs(sum(weights.values()) - 1) > 1e-9:
            raise ValueError(f"{code} 的行业权重合计不是 1")


# ---------------------------------------------------------------------------
# 从 MySQL 和 Mock 组装图数据
# ---------------------------------------------------------------------------
async def build_graph_data(session: AsyncSession, mock: dict[str, Any]) -> GraphData:
    products = list((await session.scalars(select(FinProduct).order_by(FinProduct.id))).all())
    validate_mock(mock, products)
    matrix = get_matrix()
    data = GraphData()

    # RiskLevel：固定 C1–C5
    for code in CUSTOMER_RISK_CODES:
        data.nodes["RiskLevel"].append(
            {
                "level_code": code,
                "level_name": CUSTOMER_RISK_NAMES[code],
                "description": f"可购买 {matrix.max_product_level[code]} 及以下风险等级的产品",
            }
        )

    # Industry、Market、FundManager、LOCATED_IN：Mock
    for m in mock["markets"]:
        data.nodes["Market"].append({"market_code": m["market_code"], "market_name": m["market_name"]})
    for i in mock["industries"]:
        data.nodes["Industry"].append({"industry_code": i["industry_code"], "industry_name": i["industry_name"]})
        data.rels["LOCATED_IN"].append({"industry_code": i["industry_code"], "market_code": i["market_code"]})
    managers = {}
    for fm in mock["fund_managers"]:
        managers[fm["name"]] = fm
        data.nodes["FundManager"].append(
            {
                "manager_id": fm["manager_id"],
                "name": fm["name"],
                "experience_years": fm["experience_years"],
                "return_rate": fm["return_rate"],
            }
        )

    # Product、BELONGS_TO、MANAGED_BY、SUITABLE_FOR
    for p in products:
        data.nodes["Product"].append(
            {
                "product_id": p.id,
                "product_code": p.product_code,
                "product_name": p.product_name,
                "product_type": p.product_type,
                "risk_level": p.risk_level,
                "expected_return": _f(p.expected_return),
                "status": p.status,
            }
        )
        for industry_code, weight in mock["product_industries"][p.product_code].items():
            data.rels["BELONGS_TO"].append(
                {"product_id": p.id, "industry_code": industry_code, "weight": float(weight)}
            )
        if p.fund_manager:
            fm = managers[p.fund_manager]
            data.rels["MANAGED_BY"].append(
                {"product_id": p.id, "manager_id": fm["manager_id"], "since": date.fromisoformat(fm["since"])}
            )
        for code in CUSTOMER_RISK_CODES:
            if risk_rank(p.risk_level) <= risk_rank(matrix.max_product_level[code]):
                data.rels["SUITABLE_FOR"].append({"product_id": p.id, "level_code": code})

    # Customer、HAS_RISK_LEVEL
    latest_assessment = dict(
        (
            await session.execute(
                select(FinRiskAssessment.customer_id, func.max(FinRiskAssessment.assessment_date)).group_by(
                    FinRiskAssessment.customer_id
                )
            )
        ).all()
    )
    rows = (
        await session.execute(
            select(SysUser, FinCustomerProfile)
            .outerjoin(FinCustomerProfile, FinCustomerProfile.customer_id == SysUser.id)
            .where(SysUser.user_type == "CUSTOMER")
            .order_by(SysUser.id)
        )
    ).all()
    for user, profile in rows:
        code = profile.risk_level_code if profile else None
        data.nodes["Customer"].append(
            {
                "customer_id": user.id,
                "name": mask_name(user.real_name),
                "level": user.customer_level,
                "risk_level": code,
                "total_assets": _f(profile.total_assets) if profile else None,
            }
        )
        if code:
            data.rels["HAS_RISK_LEVEL"].append(
                {
                    "customer_id": user.id,
                    "level_code": code,
                    "score": profile.risk_score,
                    "assessment_date": latest_assessment.get(user.id),
                }
            )

    # INVESTS_IN：只导"持有中"
    holdings = (
        await session.scalars(select(FinHoldings).where(FinHoldings.status == "持有中").order_by(FinHoldings.id))
    ).all()
    customer_ids = {c["customer_id"] for c in data.nodes["Customer"]}
    for h in holdings:
        if h.customer_id not in customer_ids:
            continue
        data.rels["INVESTS_IN"].append(
            {
                "customer_id": h.customer_id,
                "product_id": h.product_id,
                "shares": _f(h.shares),
                "cost_amount": _f(h.cost_amount),
                "current_value": _f(h.current_value),
            }
        )
    return data


# ---------------------------------------------------------------------------
# 写入 Neo4j
# ---------------------------------------------------------------------------
def build_statements(data: GraphData) -> list[tuple[str, dict[str, Any]]]:
    statements: list[tuple[str, dict[str, Any]]] = [(CLEAR, {})]
    for label, key in _NODE_KEYS.items():
        rows = data.nodes[label]
        if rows:
            statements.append(
                (f"UNWIND $rows AS r CREATE (n:{label} {{{key}: r.{key}}}) SET n += r", {"rows": rows})
            )
    for rel, (src_label, src_key, dst_label, dst_key, props) in _REL_SPECS.items():
        rows = data.rels[rel]
        if not rows:
            continue
        prop_map = ", ".join(f"{p}: r.{p}" for p in props)
        body = f" {{{prop_map}}}" if prop_map else ""
        statements.append(
            (
                f"UNWIND $rows AS r MATCH (a:{src_label} {{{src_key}: r.{src_key}}}) "
                f"MATCH (b:{dst_label} {{{dst_key}: r.{dst_key}}}) CREATE (a)-[:{rel}{body}]->(b)",
                {"rows": rows},
            )
        )
    return statements


async def import_graph(session: AsyncSession, client: Neo4jClient, mock: dict[str, Any] | None = None) -> GraphData:
    """建约束、清空并重建图谱，返回写入的数据（计数以 Cypher 为准，见 service.graph.get_stats）。"""
    data = await build_graph_data(session, mock or load_mock())
    await client.run_schema(CONSTRAINTS)
    await client.write_batch(build_statements(data))
    return data


async def main() -> int:
    from app.core.database import close_redis, dispose_engines, get_sessionmaker
    from app.service.graph import get_stats

    try:
        async with get_sessionmaker()() as session:
            data = await import_graph(session, get_neo4j())
        stats = await get_stats(get_neo4j())
        print("节点:", ", ".join(f"{k} {v}" for k, v in stats["nodes"].items()), f"（共 {stats['total_nodes']}）")
        print(
            "关系:",
            ", ".join(f"{k} {v}" for k, v in stats["relationships"].items()),
            f"（共 {stats['total_relationships']}）",
        )
        expected = sum(len(v) for v in data.rels.values())
        written_nodes = sum(len(v) for v in data.nodes.values())
        same = expected == stats["total_relationships"] and written_nodes == stats["total_nodes"]
        print(f"写入 {written_nodes} 个节点、{expected} 条关系，图库计数与之{'一致' if same else '不一致'}。")
        return 0
    finally:
        await close_neo4j()
        await dispose_engines()
        await close_redis()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
