"""预警分级纯函数（FR-602，OQ-03、OQ-26、OQ-27、OQ-28，架构 4.5）。

    grade(["RW-002", "RW-009"], has_history=False) -> Grade(level="yellow", confidence=Decimal("0.65"), ...)

1. 按条数（OQ-03）：1 条且无历史 → 蓝；2–3 条，或 1 条加历史 → 黄；≥ 4 条，或 ≥ 3 条加历史 → 红。
2. 按规则自带等级（OQ-26）：高风险 → 红，中高风险 → 黄，中风险和低风险 → 蓝。
3. 取两者较高的一个；置信度按最终级别固定取值（OQ-28）。

has_history 指本次命中的任一条规则在 30 天内对同一客户命中过（OQ-27），由 RiskEngine 查库后传入，
本函数不查库。阈值、置信度和等级对应都在 risk_rules.yaml 的 grading 一节。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from app.rules.config import ALERT_LEVELS, AlertLevel, GradingConfig, get_rules_config

# 库内 alert_level 存需求原文的"低/中/高"（表设计 3.7）。按架构 4.5 这份对应应只在 model/enums.py 定义一次，
# 本轮不改 model/，先放这里，交接报告里请主会话挪过去。
ALERT_LEVEL_TO_DB: dict[AlertLevel, str] = {"blue": "低", "yellow": "中", "red": "高"}
DB_TO_ALERT_LEVEL: dict[str, AlertLevel] = {v: k for k, v in ALERT_LEVEL_TO_DB.items()}


@dataclass(frozen=True)
class Grade:
    level: AlertLevel
    confidence: Decimal
    by_count: AlertLevel
    by_rule_level: AlertLevel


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
    return Grade(level=final, confidence=config.confidence[final], by_count=by_count, by_rule_level=by_rule)
