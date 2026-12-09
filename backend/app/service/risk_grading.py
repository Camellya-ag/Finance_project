"""预警分级纯函数（FR-602，OQ-03、OQ-26、OQ-27、OQ-28，架构 4.5）。

    grade(["RW-002", "RW-009"], has_history=False) -> Grade(level="yellow", confidence=Decimal("0.65"), ...)

1. 按条数（OQ-03）：1 条且无历史 → 蓝；2–3 条，或 1 条加历史 → 黄；≥ 4 条，或 ≥ 3 条加历史 → 红。
2. 按规则自带等级（OQ-26）：高风险 → 红，中高风险 → 黄，中风险和低风险 → 蓝。
3. 取两者较高的一个；置信度按最终级别固定取值（OQ-28）。

has_history 指本次命中的任一条规则在 30 天内对同一客户命中过（OQ-27），由 RiskEngine 查库后传入，
本函数不查库。阈值、置信度和等级对应都在 risk_rules.yaml 的 grading 一节。

加权综合分（OQ-59）：在等级判定之外，按"规则最高等级、命中条数、30 天历史"三项加权计算 0–1 的
score，用于解释本次证据强度、在监测响应和预警 trigger_detail 里展示。权重来自
risk_rules.yaml 的 grading.weights（默认 severity 0.45 / count 0.45 / history 0.10）。
等级仍是 OQ-03/OQ-26 的"就高"业务规则，不由线性分数替代；库内 confidence 受
ck_alert_conf CHECK 约束，只能按最终等级取 0.40/0.65/0.85。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.rules.config import ALERT_LEVELS, AlertLevel, GradingConfig, get_rules_config

# 库内 alert_level 的"低/中/高"对应只在 model/enums.py 定义一次（架构 4.5）

# 规则等级 → 0–1 的严重度分（加权综合分的第一项）
SEVERITY_SCORE: dict[str, Decimal] = {
    "高风险": Decimal("1.00"),
    "中高风险": Decimal("0.75"),
    "中风险": Decimal("0.45"),
    "低风险": Decimal("0.20"),
}
_SEVERITY_ORDER = ("低风险", "中风险", "中高风险", "高风险")
DEFAULT_WEIGHTS: dict[str, Decimal] = {
    "severity": Decimal("0.45"),
    "count": Decimal("0.45"),
    "history": Decimal("0.10"),
}


@dataclass(frozen=True)
class Grade:
    level: AlertLevel
    confidence: Decimal
    by_count: AlertLevel
    by_rule_level: AlertLevel
    score: Decimal = Decimal("0")
    score_detail: dict[str, Any] | None = None


def _rank(level: AlertLevel) -> int:
    return ALERT_LEVELS.index(level)


def level_by_count(hit_count: int, has_history: bool) -> AlertLevel:
    if hit_count < 1:
        raise ValueError("没有命中规则，不分级")
    if hit_count >= 4 or (hit_count >= 3 and has_history):
        return "red"
    if hit_count >= 2 or has_history:
        return "yellow"
    return "blue"


def _highest_severity(rule_ids: Sequence[str], rule_levels: Mapping[str, str]) -> tuple[str, str]:
    """返回 (最高风险等级名, 对应规则编号)。同等级取编号最小的规则，保证结果可复现。"""
    best_level = "低风险"
    best_rule = rule_ids[0]
    for rule_id in sorted(rule_ids):
        level_name = rule_levels[rule_id]
        if _SEVERITY_ORDER.index(level_name) > _SEVERITY_ORDER.index(best_level):
            best_level = level_name
            best_rule = rule_id
    return best_level, best_rule


def weighted_score(
    hit_rule_ids: Sequence[str],
    *,
    has_history: bool,
    rule_levels: Mapping[str, str],
    weights: Mapping[str, Decimal] | None = None,
    final_level: AlertLevel,
    confidence: Decimal,
) -> tuple[Decimal, dict[str, Any]]:
    """按规则最高等级、命中条数、30 天历史三项加权，返回 (score, score_detail)。

    - severity：命中规则里最高的自带等级，映射为 1.00/0.75/0.45/0.20；
    - count：命中条数按 4 条封顶，min(条数, 4) / 4；
    - history：30 天内有同类命中记 1，否则 0；
    - score = severity × w1 + count × w2 + history × w3，四舍五入到 4 位小数。
    """
    w = dict(weights or DEFAULT_WEIGHTS)
    severity_name, severity_rule = _highest_severity(hit_rule_ids, rule_levels)
    severity_raw = SEVERITY_SCORE[severity_name]
    count_raw = Decimal(min(len(hit_rule_ids), 4)) / Decimal(4)
    history_raw = Decimal(1) if has_history else Decimal(0)
    score = (
        severity_raw * w["severity"]
        + count_raw * w["count"]
        + history_raw * w["history"]
    ).quantize(Decimal("0.0001"))
    detail: dict[str, Any] = {
        "weights": {k: float(v) for k, v in w.items()},
        "factors": {
            "severity": {
                "rule_id": severity_rule,
                "risk_level": severity_name,
                "raw": float(severity_raw),
                "weighted": float((severity_raw * w["severity"]).quantize(Decimal("0.0001"))),
            },
            "count": {
                "hit_count": len(hit_rule_ids),
                "raw": float(count_raw),
                "weighted": float((count_raw * w["count"]).quantize(Decimal("0.0001"))),
            },
            "history": {
                "has_history": has_history,
                "raw": float(history_raw),
                "weighted": float((history_raw * w["history"]).quantize(Decimal("0.0001"))),
            },
        },
        "score": float(score),
        "level": final_level,
        "confidence": float(confidence),
        "note": "加权分用于解释证据强度；等级按 OQ-03/OQ-26 就高规则，置信度按等级固定（ck_alert_conf）",
    }
    return score, detail


def grade(
    hit_rule_ids: Sequence[str],
    *,
    has_history: bool,
    rule_levels: Mapping[str, str] | None = None,
    config: GradingConfig | None = None,
) -> Grade:
    """hit_rule_ids：本次命中的 RW 编号（至少 1 条，重复的只算一次）。
    rule_levels：RW 编号 → 规则自带等级（高风险等）；不传时取 risk_rules.yaml。"""
    ids = list(dict.fromkeys(hit_rule_ids))
    if rule_levels is None or config is None:
        rules_cfg = get_rules_config()
        if rule_levels is None:
            rule_levels = {k: v.risk_level for k, v in rules_cfg.rules.items()}
        if config is None:
            config = rules_cfg.grading

    by_count = level_by_count(len(ids), has_history)
    by_rule: AlertLevel = "blue"
    for rule_id in ids:
        candidate = config.rule_level_to_alert[rule_levels[rule_id]]
        if _rank(candidate) > _rank(by_rule):
            by_rule = candidate
    final = by_count if _rank(by_count) >= _rank(by_rule) else by_rule
    confidence = config.confidence[final]
    score, score_detail = weighted_score(
        ids,
        has_history=has_history,
        rule_levels=rule_levels,
        weights=getattr(config, "weights", None),
        final_level=final,
        confidence=confidence,
    )
    return Grade(
        level=final,
        confidence=confidence,
        by_count=by_count,
        by_rule_level=by_rule,
        score=score,
        score_detail=score_detail,
    )
