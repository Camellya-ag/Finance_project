# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""画像研判纯函数（FR-204、OQ-25）：张晓明 63 分、分档边界、缺失口径、年龄熔断。"""

from __future__ import annotations

from datetime import date

import pytest

from app.service.judge import (
    JudgeInput,
    compute_age,
    judge,
    judge_level,
    parse_experience_years,
)

pytestmark = pytest.mark.db  # 纯函数测试不碰库，标记仅为与其他用例一致的选择器


def zhangxiaoming_input() -> JudgeInput:
    """研判规则第十二条示例（2026-12-04 实足 27 岁，落 26–35 档 10 分）。"""
    return JudgeInput(
        age=compute_age(date(1999, 3, 15), date(2026, 12, 4)),
        education="本科",
        occupation="互联网公司产品经理",
        annual_income=150000,
        total_assets=120000,
        experience_years=2.0,
        product_type="混合基金",
        annual_return_pct=6.5,
        risk_level_code="C2",
        emotional_deduction=-2,
        max_loss_tolerance="10%-20%",
    )


def test_zhangxiaoming_example_is_63_c4():
    r = judge(zhangxiaoming_input())
    assert r.total_score == 63
    assert r.level_code == "C4"
    # 第十二条示例的维度分值：17.5 + 17.5 + 8.0 + 20.0
    assert r.dim_basic == pytest.approx(17.5)
    assert r.dim_experience == pytest.approx(17.5)
    assert (r.dim_preference, r.dim_behavior) == (8.0, 20.0)
    assert r.age_fused is False


@pytest.mark.parametrize(
    ("score", "expected"),
    [(0, "C1"), (25, "C1"), (26, "C2"), (40, "C2"), (41, "C3"), (60, "C3"), (61, "C4"), (80, "C4"), (81, "C5"), (100, "C5")],
)
def test_judge_bands(score, expected):
    assert judge_level(score) == expected


def test_age_fuse_under_18_and_over_80():
    base = zhangxiaoming_input()
    for age, fused in ((17, True), (18, False), (80, False), (81, True)):
        r = judge(JudgeInput(**{**base.__dict__, "age": age}))
        assert r.age_fused is fused, age


def test_compute_age_full_years():
    today = date(2026, 12, 4)
    assert compute_age(date(1999, 3, 15), today) == 27
    assert compute_age(date(1999, 12, 4), today) == 27  # 当天生日已满
    assert compute_age(date(1999, 12, 5), today) == 26  # 还没过生日
    assert compute_age(None, today) is None
    # 2 月 29 日出生：平年 2 月 28 日还没到生日
    assert compute_age(date(2000, 2, 29), date(2026, 2, 28)) == 25
    assert compute_age(date(2000, 2, 29), date(2026, 3, 1)) == 26


def test_defaults_are_conservative_and_deterministic():
    """全缺失输入：每个细项走最低/保守档，结果确定可复现。"""
    r1 = judge(JudgeInput())
    r2 = judge(JudgeInput())
    assert r1 == r2
    # 维度一：年龄 3 + 学历 4 + 职业 2 + 收入 3 + 资产 2 = 14 → 14/5/10*25 = 7.0
    assert r1.dim_basic == pytest.approx(7.0)
    # 维度二：年限缺失 3 + 产品缺失 2 + 频率默认 7 + 收益缺失 3 = 15 → 15/4/10*25 = 9.375
    assert r1.dim_experience == 9.375
    # 维度三：无问卷最低档 5 + 0 + 0 = 5
    assert r1.dim_preference == 5.0
    # 维度四：无异常 20
    assert r1.dim_behavior == 20.0
    assert r1.total_score == round(7.0 + 9.375 + 5.0 + 20.0)


def test_parse_experience_years():
    assert parse_experience_years("0-1年") == 0.5
    assert parse_experience_years("1-3年") == 1.0
    assert parse_experience_years("10年以上") == 10.0
    assert parse_experience_years(None) is None
    assert parse_experience_years("不存在") is None


def test_preference_dimension_clamped_to_30():
    r = judge(JudgeInput(risk_level_code="C5", emotional_deduction=0, max_loss_tolerance="40%以上"))
    assert r.dim_preference == 30.0  # 25 + 5 封顶 30
    r2 = judge(JudgeInput(risk_level_code="C1", emotional_deduction=-8, max_loss_tolerance="不能承受任何亏损"))
    assert r2.dim_preference == 0.0  # 5 - 8 - 5 封底 0
