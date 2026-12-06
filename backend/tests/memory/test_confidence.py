# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""基础置信分（FR-703）：记忆设计 §4.2 的 5 行示例逐行复现，钳制与衰减边界。

示例的"结果"列是两位小数，所以按 round(score, 2) 断言。
注意：示例第 3 行文档写 0.79，但按其同行公式 (0.6 + 0.20 − 0) × 0.995 算的是 0.796，
按精确衰减 0.99452 算是 0.7956，四舍五入都是 0.80——第 3 行是示例自身的笔误，
以公式为准（OQ-14：需求与设计冲突时以需求为准；需求 F4.3 与公式一致），差异已写进交接报告。
"""

from __future__ import annotations

import pytest

from app.service.confidence import (
    base_confidence,
    gain_penalty,
    source_initial,
    time_decay,
)

pytestmark = pytest.mark.db


# 记忆设计 §4.2 的 5 行示例：AI 对话提取"我偏好债券基金"，初始 0.6
# (事件, 天数 age_days, 证据数, 冲突数, 文档结果)
EXAMPLE_ROWS = [
    ("首次提到", 0, 0, 0, 0.60),
    ("又提到一次", 3, 1, 0, 0.65),
    ("行为印证（多次买债券）", 10, 4, 0, 0.80),  # 文档写 0.79，公式算出 0.7956≈0.80，以公式为准
    ("却说想试试股票", 30, 4, 1, 0.69),
    ("一年后不再提及", 365, 4, 1, 0.56),
]


@pytest.mark.parametrize(("label", "age_days", "evidence", "conflict", "expected"), EXAMPLE_ROWS)
def test_memory_design_example_rows(label, age_days, evidence, conflict, expected):
    """5 行示例逐行一致：round(score, 2) 等于文档两位小数结果。"""
    score = base_confidence("AI对话提取", age_days=age_days, evidence_count=evidence, conflict_count=conflict)
    assert round(score, 2) == expected, label


def test_source_initial_four_tiers_and_unknown():
    """来源初值需求 4 档（OQ-12，不含"行为推断"）；未知来源按默认值 0.2。"""
    assert source_initial("风评问卷") == 0.9
    assert source_initial("AI对话提取") == 0.6
    assert source_initial("用户自述") == 0.4
    assert source_initial("默认值") == 0.2
    assert source_initial("行为推断") == 0.2  # 不做行为推断（OQ-12），按未知来源
    assert source_initial("随便什么来源") == 0.2


def test_gain_penalty_rules():
    """增益每条 +0.05、上限 +0.3；惩罚每次 -0.1 无上限；负计数按 0。"""
    assert gain_penalty(0, 0) == (0.0, 0.0)
    assert gain_penalty(1, 0) == (0.05, 0.0)
    assert gain_penalty(6, 0)[0] == 0.30  # 6 × 0.05 正好到上限
    assert gain_penalty(10, 0)[0] == 0.30  # 超过上限不再涨
    assert gain_penalty(0, 3) == (0.0, pytest.approx(0.3))
    assert gain_penalty(-2, -1) == (0.0, 0.0)


def test_time_decay_linear_and_floor():
    """每年线性衰减 20%（OQ-12）：1 年剩 0.8，5 年及以后为 0；按天计龄（OQ-23）。"""
    assert time_decay(0) == 1.0
    assert time_decay(365) == pytest.approx(0.8)
    assert time_decay(365 * 5) == 0.0
    assert time_decay(365 * 10) == 0.0  # 下限 0，不为负
    assert time_decay(-30) == 1.0  # 负天数按 0 计


def test_base_confidence_clamped_to_zero_one():
    """钳制到 [0, 1]：问卷满证据也不超过 1；多重冲突乘衰减不为负。"""
    high = base_confidence("风评问卷", age_days=0, evidence_count=10, conflict_count=0)
    assert high == 1.0  # (0.9 + 0.3) × 1.0 = 1.2 → 钳到 1
    low = base_confidence("默认值", age_days=0, evidence_count=0, conflict_count=5)
    assert low == 0.0  # (0.2 - 0.5) × 1.0 < 0 → 钳到 0
    assert 0.0 <= base_confidence("AI对话提取", age_days=4000, evidence_count=0, conflict_count=0) <= 1.0
