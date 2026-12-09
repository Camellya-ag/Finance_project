"""预警分级（FR-602）：命中 1–4 条 × 有无 30 天同类历史的 8 种组合（OQ-03、OQ-27），
加单条命中 RW-011（高风险）直接为红的就高用例（OQ-26）。每例核对置信度（OQ-28）。
另核对 OQ-59 的加权综合分：规则最高等级、命中条数、30 天历史三项按配置权重合成。

8 种组合只用中风险（RW-001、007、012、015）和低风险（RW-008）规则，规则自带等级不抬高级别。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.rules.config import get_rules_config
from app.service.risk_grading import DEFAULT_WEIGHTS, SEVERITY_SCORE, grade, weighted_score

MEDIUM_OR_LOW = ["RW-001", "RW-007", "RW-012", "RW-008"]
CONFIDENCE = {"blue": Decimal("0.40"), "yellow": Decimal("0.65"), "red": Decimal("0.85")}

CASES = [
    (MEDIUM_OR_LOW[:1], False, "blue"),
    (MEDIUM_OR_LOW[:1], True, "yellow"),
    (MEDIUM_OR_LOW[:2], False, "yellow"),
    (MEDIUM_OR_LOW[:2], True, "yellow"),
    (MEDIUM_OR_LOW[:3], False, "yellow"),
    (MEDIUM_OR_LOW[:3], True, "red"),
    (MEDIUM_OR_LOW[:4], False, "red"),
    (MEDIUM_OR_LOW[:4], True, "red"),
    (["RW-011"], False, "red"),  # 高风险规则就高
]


@pytest.mark.parametrize(
    ("rules", "has_history", "level"),
    CASES,
    ids=[f"{len(r)}条-{'有' if h else '无'}历史-{r[0]}" for r, h, _ in CASES],
)
def test_grade(rules: list[str], has_history: bool, level: str) -> None:
    g = grade(rules, has_history=has_history)
    assert g.level == level
    assert g.confidence == CONFIDENCE[level]
    assert 0 <= g.score <= 1
    assert g.score_detail is not None
    assert g.score_detail["level"] == level
    assert g.score_detail["confidence"] == float(CONFIDENCE[level])
    assert sum(g.score_detail["weights"].values()) == pytest.approx(1.0)


SCORE_CASES = [
    # 规则、历史、期望分数（0.45 × 严重度 + 0.45 × 条数/4 + 0.10 × 历史）
    (["RW-008"], False, "0.2025"),  # 低风险 1 条
    (["RW-001"], False, "0.3150"),  # 中风险 1 条
    (["RW-017"], False, "0.4500"),  # 中高风险 1 条
    (["RW-011"], False, "0.5625"),  # 高风险 1 条
    (["RW-001", "RW-007"], False, "0.4275"),  # 中风险 2 条
    (["RW-001", "RW-007", "RW-012"], False, "0.5400"),  # 中风险 3 条
    (["RW-001", "RW-007", "RW-012", "RW-015"], False, "0.6525"),  # 中风险 4 条
    (["RW-001"], True, "0.4150"),  # 中风险 1 条 + 历史
    (["RW-001", "RW-007", "RW-012"], True, "0.6400"),  # 中风险 3 条 + 历史
]


@pytest.mark.parametrize(("rules", "has_history", "score"), SCORE_CASES)
def test_weighted_score(rules: list[str], has_history: bool, score: str) -> None:
    g = grade(rules, has_history=has_history)
    assert g.score == Decimal(score)
    detail = g.score_detail or {}
    assert detail["score"] == float(Decimal(score))
    assert detail["factors"]["count"]["hit_count"] == len(rules)
    assert detail["factors"]["history"]["has_history"] is has_history


def test_weighted_score_uses_highest_severity_and_smallest_rule_id() -> None:
    """多规则命中时严重度取最高等级；同等级取编号最小的规则，结果可复现。"""
    levels = {"RW-001": "中风险", "RW-011": "高风险", "RW-017": "中高风险"}
    score, detail = weighted_score(
        ["RW-017", "RW-011", "RW-001"],
        has_history=False,
        rule_levels=levels,
        final_level="red",
        confidence=Decimal("0.85"),
    )
    assert detail["factors"]["severity"]["risk_level"] == "高风险"
    assert detail["factors"]["severity"]["rule_id"] == "RW-011"
    assert detail["factors"]["severity"]["raw"] == float(SEVERITY_SCORE["高风险"])
    assert score == Decimal("0.7875")  # 0.45 严重度 + 0.3375 条数（3 条）


def test_grading_weights_configured_and_sum_to_one() -> None:
    weights = get_rules_config().grading.weights
    assert set(weights) == {"severity", "count", "history"}
    assert sum(weights.values()) == Decimal("1")
    assert weights == DEFAULT_WEIGHTS
