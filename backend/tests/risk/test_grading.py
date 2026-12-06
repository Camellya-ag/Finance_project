"""预警分级 9 例（FR-602）：命中 1–4 条 × 有无 30 天同类历史的 8 种组合（OQ-03、OQ-27），
加单条命中 RW-011（高风险）直接为红的就高用例（OQ-26）。每例核对置信度（OQ-28）。

8 种组合只用中风险（RW-001、007、012、015）和低风险（RW-008）规则，规则自带等级不抬高级别。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.service.risk_grading import grade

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
