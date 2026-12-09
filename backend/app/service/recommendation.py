"""推荐流水线（FR-405、FR-406，架构 4.1、4.8）：

    读画像 → 适当性过滤（SuitabilityService.filter_suitable）→ 图谱增强 → 多因子排序 rank_products → 取前 N + 理由

- 先过滤后排序：候选在进入排序前已通过适当性，排序只能改变顺序，不能把被拒产品放回来。
  本模块没有任何风险等级比较，适当性只在 SuitabilityService 里判定；不用图谱的 SUITABLE_FOR 过滤。
- 风评过期、缺失等原因让所有产品都不通过时，用 ensure_suitable 抛 1005（API 2.6，data 里有 reason_code），
  不出推荐（FR-209）。
- 默认 3 款（weights.yaml 的 default_count）；合格产品不足时只返回合格的，并在 shortage_note 里说明（FR-406）。
- 理由从画像对象里取值，不让 LLM 编；每款至少有一条引用画像字段（风险等级）的理由，值与画像一致。
- 图谱增强：客户现有行业占比 + 候选产品所属行业，给"行业分散度"打分。图库不可用时该项缺席、degraded 带 "neo4j"、
  回复里说明没有评估行业分散度，适当性过滤不受影响（它不依赖图谱）。
- 客户有未结案预警（未处理、处理中）时排序加惩罚，并带 risk_alert_notice（FR-803）。
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.base import BaseTool, ToolRequest
from app.ai.tools.graph_tools import GraphIndustryDistributionTool, GraphProductIndustryTool, graph_unavailable
from app.ai.tools.neo4j_tool import Neo4jClient
from app.core.exceptions import NotFoundError
from app.model.entities import FinCustomerProfile, FinHoldings, FinProduct, FinRiskAlert, SysUser
from app.service.ranking import Candidate, RankContext, RankedProduct, get_weights, horizon_from_text, rank_products
from app.service.suitability import ReasonCode, SuitabilityService, get_matrix

logger = logging.getLogger("app.recommendation")

OPEN_ALERT_STATUSES = ("未处理", "处理中")
GRAPH_DEGRADED_NOTE = "图谱服务不可用，未评估行业分散度"
MAX_COUNT = 10

# 用户点名风格 → 优先展示的产品风险等级（验收修复 2026-12-09，题 17）。
# 只影响挑选顺序，不构成适当性过滤；所有产品仍先过 SuitabilityService。
STYLE_PREFERRED_LEVELS: dict[str, tuple[str, ...]] = {
    "稳健": ("R1", "R2"),
    "保守": ("R1",),
    "平衡": ("R2", "R3"),
    "进取": ("R3", "R4"),
    "激进": ("R4", "R5"),
}
_STYLE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("稳健", ("R1", "R2")),
    ("保守", ("R1",)),
    ("平衡", ("R2", "R3")),
    ("进取", ("R3", "R4")),
    ("激进", ("R4", "R5")),
)


def preferred_levels_from_text(text: str | None) -> tuple[str, ...]:
    """从用户提问里识别点名的风险风格，返回优先风险等级；没点名返回空。"""
    if not text:
        return ()
    for keyword, levels in _STYLE_KEYWORDS:
        if keyword in text:
            return levels
    return ()


@dataclass
class Reason:
    text: str
    profile_field: str | None
    value: str | None


@dataclass
class Recommendation:
    product_id: int
    product_code: str
    product_name: str
    product_type: str
    risk_level: str
    expected_return: str | None
    score: str
    reasons: list[Reason] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RecommendationResult:
    customer_id: int
    risk_level_code: str | None
    rule_version: str
    recommendations: list[Recommendation]
    filtered_out: int
    risk_alert_notice: str | None = None
    shortage_note: str | None = None
    reasoning: str = ""
    degraded: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "customer_id": self.customer_id,
            "risk_level_code": self.risk_level_code,
            "rule_version": self.rule_version,
            "recommendations": [r.to_dict() for r in self.recommendations],
            "filtered_out": self.filtered_out,
            "risk_alert_notice": self.risk_alert_notice,
        }


def _active_units(profile: FinCustomerProfile) -> dict[str, dict[str, Any]]:
    return {u["tag"]: u for u in (profile.memory_units or []) if u.get("status") == "active" and "tag" in u}


def _preference_texts(profile: FinCustomerProfile) -> list[str]:
    """画像里的产品偏好：product_preference 列（列表或字典）和 product_preference 标签。"""
    texts: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            texts.append(node)
        elif isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            for k, v in node.items():
                walk(k)
                walk(v)

    walk(profile.product_preference)
    unit = _active_units(profile).get("product_preference")
    if unit and isinstance(unit.get("content"), str):
        texts.append(unit["content"])
    return texts


async def _run_tool(tool: BaseTool, params: dict[str, Any], trace_id: str | None, out: RecommendationResult):
    resp = await tool.run(ToolRequest(tool.name, params, caller_agent="advisor", trace_id=trace_id))
    out.tool_calls.append(resp.to_call_record(tool.name))
    if graph_unavailable(resp):
        if "neo4j" not in out.degraded:
            out.degraded.append("neo4j")
        return None
    return resp.result if resp.ok else None


def _money_wan(value: Decimal) -> str:
    return f"{value / Decimal(10000):,.1f}"


def _build_reasons(
    ranked: RankedProduct,
    profile: FinCustomerProfile,
    ctx: RankContext,
    *,
    industry_names: dict[str, str],
    top_industry: tuple[str, float] | None,
    product_industries: dict[str, float] | None,
) -> list[Reason]:
    c = ranked.candidate
    reasons = [
        Reason(
            f"您的风险等级为{profile.risk_level or ''}（{profile.risk_level_code}），"
            f"本产品为 {c.risk_level}，在您可购买的范围内",
            "risk_level_code",
            profile.risk_level_code,
        )
    ]
    if c.product_type in ctx.preferred_types:
        reasons.append(
            Reason(
                f"您的画像偏好{c.product_type}类产品，本产品属于{c.product_type}", "product_preference", c.product_type
            )
        )
    if ctx.horizon and ranked.factors.get("preference_match") is not None:
        from app.service.ranking import term_bucket

        if term_bucket(c.term_days) == ctx.horizon:
            reasons.append(
                Reason(
                    f"您的投资期限偏好为{ctx.horizon}，本产品期限{c.term_days}天"
                    if c.term_days
                    else f"您的投资期限偏好为{ctx.horizon}，本产品为活期",
                    "investment_horizon",
                    ctx.horizon,
                )
            )
    if profile.total_assets is not None and c.expected_return is not None and len(reasons) < 3:
        reasons.append(
            Reason(
                f"您的总资产约 {_money_wan(profile.total_assets)} 万元，本产品预期收益 {c.expected_return}%",
                "total_assets",
                str(profile.total_assets),
            )
        )
    div = ranked.factors.get("diversification")
    if div is not None and top_industry and product_industries is not None:
        name, ratio = top_industry
        mine = "、".join(industry_names.get(code, code) for code in list(product_industries)[:2])
        if div >= 0.5:
            reasons.append(
                Reason(f"您现有持仓最集中在{name}（{ratio:.2f}%），本产品配置{mine}，有助于分散行业集中度", None, None)
            )
        else:
            reasons.append(
                Reason(f"提示：本产品配置{mine}，与您现有持仓最集中的{name}（{ratio:.2f}%）有重合", None, None)
            )
    if c.held:
        reasons.append(Reason("您已持有该产品，可考虑追加或选择其他产品分散配置", None, None))
    return reasons


async def risk_alert_notice(db: AsyncSession, customer_id: int) -> str | None:
    """按预警等级及最新编号选取一条未结案预警。"""
    alert = await db.scalar(
        select(FinRiskAlert)
        .where(FinRiskAlert.customer_id == customer_id, FinRiskAlert.status.in_(OPEN_ALERT_STATUSES))
        .order_by(
            case((FinRiskAlert.alert_level == "高", 0), (FinRiskAlert.alert_level == "中", 1), else_=2),
            FinRiskAlert.id.desc(),
        )
        .limit(1)
    )
    if alert is None:
        return None
    if alert.alert_level == "高":
        return f"该客户存在未结案的红色风控预警（编号 {alert.alert_no}），推荐仅供参考。"
    return f"该客户存在未结案的风控预警（编号 {alert.alert_no}，等级 {alert.alert_level}），推荐仅供参考。"


async def recommend(
    db: AsyncSession,
    customer_id: int,
    count: int | None = None,
    *,
    client: Neo4jClient | None = None,
    trace_id: str | None = None,
    preferred_levels: tuple[str, ...] = (),
) -> RecommendationResult:
    """为客户生成推荐。授权由调用方做（API 层或 Agent 的 authorize）。"""
    weights = get_weights().rank
    count = max(1, min(MAX_COUNT, count if count is not None else weights.default_count))

    user = await db.get(SysUser, customer_id)
    if user is None or user.user_type != "CUSTOMER":
        raise NotFoundError("客户不存在")
    profile = (
        await db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id))
    ).first()
    products = list((await db.scalars(select(FinProduct).order_by(FinProduct.id))).all())
    by_id = {p.id: p for p in products}
    rule_version = get_matrix().version

    # 1. 适当性过滤：唯一判定点
    passed_ids = await SuitabilityService.filter_suitable(customer_id, [p.id for p in products], db)
    filtered_out = len(products) - len(passed_ids)
    out = RecommendationResult(
        customer_id=customer_id,
        risk_level_code=profile.risk_level_code if profile else None,
        rule_version=rule_version,
        recommendations=[],
        filtered_out=filtered_out,
    )

    out.risk_alert_notice = await risk_alert_notice(db, customer_id)

    if not passed_ids:
        # 全部不通过：先找一个"不是因为停售"的产品，抛出它的 1005（风评过期、缺失、年龄熔断等）
        for p in products:
            res = await SuitabilityService.check(customer_id, p.id, db)
            if res.reason_code != ReasonCode.PRODUCT_NOT_ON_SALE:
                await SuitabilityService.ensure_suitable(customer_id, p.id, db)
        out.shortage_note = "当前没有在售产品，无法推荐"
        return out
    assert profile is not None  # noqa: S101 - 有通过的产品说明画像和风评都有效

    # 2. 图谱增强
    ctx = RankContext(has_open_alert=False)
    held_ids = set(
        (
            await db.scalars(
                select(FinHoldings.product_id).where(
                    FinHoldings.customer_id == customer_id, FinHoldings.status == "持有中"
                )
            )
        ).all()
    )
    ctx.has_open_alert = bool(out.risk_alert_notice)

    known_types = {p.product_type for p in products}
    texts = _preference_texts(profile)
    ctx.preferred_types = frozenset(t for t in known_types if any(t in s for s in texts))
    horizon_unit = _active_units(profile).get("investment_horizon")
    ctx.horizon = horizon_from_text(horizon_unit.get("content") if horizon_unit else None)

    industry_names: dict[str, str] = {}
    top_industry: tuple[str, float] | None = None
    product_info: dict[int, dict[str, Any]] | None = None
    dist = await _run_tool(GraphIndustryDistributionTool(client), {"customer_id": customer_id}, trace_id, out)
    if dist is not None:
        ctx.industry_ratio = {d["industry_code"]: d["ratio"] / 100 for d in dist}
        industry_names.update({d["industry_code"]: d["industry"] for d in dist})
        if dist:
            top_industry = (dist[0]["industry"], dist[0]["ratio"])
        product_info = await _run_tool(GraphProductIndustryTool(client), {"product_ids": passed_ids}, trace_id, out)
        if product_info is None:
            ctx.industry_ratio = None  # 候选的行业没取到，整项缺席，不让一半产品有分一半没有

    candidates = []
    for pid in passed_ids:
        p = by_id[pid]
        industries: dict[str, float] | None = None
        if product_info is not None and pid in product_info:
            industries = {i["industry_code"]: float(i["weight"] or 0) for i in product_info[pid]["industries"]}
            industry_names.update({i["industry_code"]: i["industry"] for i in product_info[pid]["industries"]})
        candidates.append(
            Candidate(
                product_id=p.id,
                product_code=p.product_code,
                product_name=p.product_name,
                product_type=p.product_type,
                risk_level=p.risk_level,
                expected_return=p.expected_return,
                term_days=p.term_days,
                fund_manager=p.fund_manager,
                industries=industries,
                held=pid in held_ids,
            )
        )

    # 3. 排序、取前 N、理由
    ranked_all = rank_products(candidates, ctx, weights)
    if preferred_levels:
        # 用户点名风格（稳健/保守/平衡/进取/激进）：优先取该风险段的产品；
        # 该风格段不足 count 时由其他合格产品补足，并在 shortage_note 如实说明。
        preferred = [r for r in ranked_all if r.candidate.risk_level in preferred_levels]
        others = [r for r in ranked_all if r.candidate.risk_level not in preferred_levels]
        style_label = "/".join(preferred_levels)
        if preferred and len(preferred) < count:
            out.shortage_note = (
                f"您要求的风格（{style_label}）合格产品只有 {len(preferred)} 款，已用其他合格产品补足；"
                "这些产品同样通过适当性校验"
            )
        elif not preferred:
            out.shortage_note = (
                f"您要求的风格（{style_label}）没有合格产品，以下是通过适当性校验的其他产品"
            )
        ranked = (preferred + others)[:count] if preferred else ranked_all[:count]
    else:
        ranked = ranked_all[:count]
    for r in ranked:
        c = r.candidate
        out.recommendations.append(
            Recommendation(
                product_id=c.product_id,
                product_code=c.product_code,
                product_name=c.product_name,
                product_type=c.product_type,
                risk_level=c.risk_level,
                expected_return=None if c.expected_return is None else str(c.expected_return),
                score=f"{r.score:.2f}",
                reasons=_build_reasons(
                    r,
                    profile,
                    ctx,
                    industry_names=industry_names,
                    top_industry=top_industry,
                    product_industries=c.industries,
                ),
            )
        )

    if len(passed_ids) < count and out.shortage_note is None:
        out.shortage_note = f"符合您适当性要求的在售产品只有 {len(passed_ids)} 款，不足 {count} 款，已如实返回"
    parts = [
        f"适当性规则 {rule_version}：共 {len(products)} 款产品，{filtered_out} 款不符合要求，{len(passed_ids)} 款合格；"
        "对合格产品按预期收益、偏好匹配、行业分散度综合排序"
    ]
    if "neo4j" in out.degraded:
        parts.append(f"（{GRAPH_DEGRADED_NOTE}）")
    if out.risk_alert_notice:
        parts.append("；存在未结案预警，高风险产品已降权")
    out.reasoning = "".join(parts)
    return out
