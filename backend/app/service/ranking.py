"""产品排序与权重配置（架构 4.8，FR-404、FR-405）。

- load_weights / get_weights：读 config_data/weights.yaml，校验后缓存（改配置需重启；测试用 reset_weights_cache）。
  配置缺失或不合法抛 WeightsConfigError（500），不用内置默认值顶替，避免悄悄用错权重。
- rank_products：纯函数，只给"已通过适当性"的候选产品排序。它不读库、不比较风险等级是否合适，
  所以不可能把被拒产品放回来；适当性只在 SuitabilityService 里判定（架构 4.1）。

打分：加分项（预期收益、偏好匹配、行业分散度）各自归一化到 0–1，按权重加权平均；
某一项缺席（图谱不可用、画像没有偏好信息）时，该项不参与，其余权重按比例放大，不用中性分数充数。
再扣罚分项（未结案预警按风险等级扣、已持有扣分），总分夹到 [0, 1]。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from app.core.config import BACKEND_ROOT, get_settings
from app.core.exceptions import AppError
from app.model.enums import CUSTOMER_RISK_CODES, risk_rank

logger = logging.getLogger("app.ranking")

CONFIG_DIR = BACKEND_ROOT / "app" / "config_data"
MAX_RISK_RANK = 5


class WeightsConfigError(AppError):
    http_status = 500
    code = 500
    default_message = "权重配置不可用"


@dataclass(frozen=True)
class GraphRagWeights:
    vector_weight: float
    graph_weight: float
    top_k: int
    graph_hop_decay: float
    vector_missing_score: float


@dataclass(frozen=True)
class RankWeights:
    default_count: int
    expected_return: float
    preference_match: float
    diversification: float
    alert_penalty: float
    held_penalty: float


@dataclass(frozen=True)
class Weights:
    version: str
    graph_rag: GraphRagWeights
    rank: RankWeights
    allocation: dict[str, dict[str, int]]


def _num(node: Any, *keys: str) -> float:
    cur = node
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            raise WeightsConfigError(f"权重配置缺少 {'.'.join(keys)}")
        cur = cur[k]
    if isinstance(cur, bool) or not isinstance(cur, int | float) or cur < 0:
        raise WeightsConfigError(f"权重配置 {'.'.join(keys)} 必须是非负数")
    return float(cur)


def parse_weights(raw: Any) -> Weights:
    if not isinstance(raw, dict):
        raise WeightsConfigError("权重配置不是对象")
    version = raw.get("version")
    if not isinstance(version, str) or not version.strip():
        raise WeightsConfigError("权重配置 version 为空")

    gr = GraphRagWeights(
        vector_weight=_num(raw, "graph_rag", "vector_weight"),
        graph_weight=_num(raw, "graph_rag", "graph_weight"),
        top_k=int(_num(raw, "graph_rag", "top_k")),
        graph_hop_decay=_num(raw, "graph_rag", "graph_hop_decay"),
        vector_missing_score=_num(raw, "graph_rag", "vector_missing_score"),
    )
    if abs(gr.vector_weight + gr.graph_weight - 1) > 1e-9:
        raise WeightsConfigError("GraphRAG 融合权重之和必须为 1")
    if gr.top_k < 1:
        raise WeightsConfigError("graph_rag.top_k 必须 ≥ 1")

    rk = RankWeights(
        default_count=int(_num(raw, "rank_products", "default_count")),
        expected_return=_num(raw, "rank_products", "expected_return"),
        preference_match=_num(raw, "rank_products", "preference_match"),
        diversification=_num(raw, "rank_products", "diversification"),
        alert_penalty=_num(raw, "rank_products", "alert_penalty"),
        held_penalty=_num(raw, "rank_products", "held_penalty"),
    )
    if rk.default_count < 1:
        raise WeightsConfigError("rank_products.default_count 必须 ≥ 1")
    if rk.expected_return + rk.preference_match + rk.diversification <= 0:
        raise WeightsConfigError("rank_products 的加分项权重不能全为 0")

    allocation_raw = raw.get("allocation")
    if not isinstance(allocation_raw, dict) or set(allocation_raw) != set(CUSTOMER_RISK_CODES):
        raise WeightsConfigError("allocation 必须且只能覆盖 C1–C5")
    allocation: dict[str, dict[str, int]] = {}
    for code, ratios in allocation_raw.items():
        if not isinstance(ratios, dict) or not ratios or sum(ratios.values()) != 100:
            raise WeightsConfigError(f"allocation.{code} 的比例合计必须为 100")
        allocation[str(code)] = {str(k): int(v) for k, v in ratios.items()}
    return Weights(version=version.strip(), graph_rag=gr, rank=rk, allocation=allocation)


def weights_path() -> Path:
    return CONFIG_DIR / get_settings().WEIGHTS_FILE


def load_weights(path: Path | None = None) -> Weights:
    path = path or weights_path()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise WeightsConfigError(f"权重配置读取失败：{type(exc).__name__}") from exc
    return parse_weights(raw)


_cache: Weights | None = None


def get_weights() -> Weights:
    global _cache
    if _cache is None:
        _cache = load_weights()
    return _cache


def reset_weights_cache() -> None:
    global _cache
    _cache = None


# ---------------------------------------------------------------------------
# 排序
# ---------------------------------------------------------------------------
HORIZONS = ("短期", "中期", "长期")


def term_bucket(term_days: int) -> str:
    """产品期限分档：活期（0）和 90 天以内算短期，一年以内算中期，其余长期。"""
    if term_days <= 90:
        return "短期"
    if term_days <= 365:
        return "中期"
    return "长期"


def horizon_from_text(text: str | None) -> str | None:
    """从画像标签的取值里认出投资期限档位（含"短期""中期""长期"字样）；认不出返回 None，不猜。"""
    if not text:
        return None
    for horizon in HORIZONS:
        if horizon in text:
            return horizon
    return None


@dataclass
class Candidate:
    product_id: int
    product_code: str
    product_name: str
    product_type: str
    risk_level: str
    expected_return: Decimal | None
    term_days: int
    fund_manager: str | None = None
    industries: dict[str, float] | None = None  # 行业编码 → 权重；None 表示图谱不可用，未取到
    held: bool = False


@dataclass
class RankContext:
    preferred_types: frozenset[str] = frozenset()
    horizon: str | None = None
    industry_ratio: dict[str, float] | None = None  # 客户现有持仓的行业占比（0–1）；None 表示图谱不可用
    has_open_alert: bool = False


@dataclass
class RankedProduct:
    candidate: Candidate
    score: float
    factors: dict[str, float | None] = field(default_factory=dict)


def _preference_factor(c: Candidate, ctx: RankContext) -> float | None:
    signals: list[float] = []
    if ctx.preferred_types:
        signals.append(1.0 if c.product_type in ctx.preferred_types else 0.0)
    if ctx.horizon:
        signals.append(1.0 if term_bucket(c.term_days) == ctx.horizon else 0.0)
    return sum(signals) / len(signals) if signals else None


def _diversification_factor(c: Candidate, ctx: RankContext) -> float | None:
    if ctx.industry_ratio is None or c.industries is None:
        return None
    overlap = sum(w * ctx.industry_ratio.get(code, 0.0) for code, w in c.industries.items())
    return max(0.0, min(1.0, 1.0 - overlap))


def rank_products(
    candidates: list[Candidate], ctx: RankContext, weights: RankWeights | None = None
) -> list[RankedProduct]:
    """给已通过适当性的候选排序，分数从高到低；同分按预期收益、产品编号，保证结果稳定。"""
    w = weights or get_weights().rank
    best_return = max((float(c.expected_return) for c in candidates if c.expected_return is not None), default=0.0)
    weight_of = {
        "expected_return": w.expected_return,
        "preference_match": w.preference_match,
        "diversification": w.diversification,
    }

    ranked: list[RankedProduct] = []
    for c in candidates:
        ret = float(c.expected_return) / best_return if c.expected_return is not None and best_return > 0 else 0.0
        factors: dict[str, float | None] = {
            "expected_return": ret,
            "preference_match": _preference_factor(c, ctx),
            "diversification": _diversification_factor(c, ctx),
        }
        active = {k: v for k, v in factors.items() if v is not None and weight_of[k] > 0}
        total = sum(weight_of[k] for k in active)
        base = sum(weight_of[k] * v for k, v in active.items()) / total if total > 0 else 0.0
        penalty = 0.0
        if ctx.has_open_alert:
            penalty += w.alert_penalty * risk_rank(c.risk_level) / MAX_RISK_RANK
        if c.held:
            penalty += w.held_penalty
        factors["penalty"] = penalty
        ranked.append(RankedProduct(candidate=c, score=max(0.0, min(1.0, base - penalty)), factors=factors))

    ranked.sort(key=lambda r: (-r.score, -(float(r.candidate.expected_return or 0)), r.candidate.product_id))
    return ranked
