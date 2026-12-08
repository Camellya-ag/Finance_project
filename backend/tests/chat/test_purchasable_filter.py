"""可购产品约束解析与过滤的单元测试（纯函数，无 DB/LLM）。

语义口径（2026-12-08 用户定）：
- 类型/起投金额/期限/风险等级上限是过滤语义，多维度 AND；
- "费率低"是排序语义（升序），不是过滤；
- 裸数字（无万/千/元单位）不匹配金额——避免把"R3以内""一年以内"误当金额。
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.service.purchasable_filter import apply_constraints, parse_constraints


def _p(product_type="债券基金", min_amount="1000", term_days=365, risk_level="R2", fee="0.001", pid=1):
    return SimpleNamespace(
        product_type=product_type, min_amount=Decimal(min_amount), term_days=term_days,
        risk_level=risk_level, purchase_fee_rate=Decimal(fee), id=pid,
    )


@pytest.mark.parametrize(
    ("text", "expect_desc"),
    [
        ("我只想购买债券基金", "类型为债券基金"),
        ("我想买债基", "类型为债券基金"),
        ("5万以内起投的产品有哪些", "起投50,000元以内"),
        ("一年以内期限的产品", "期限365天以内"),
        ("半年以内的债基", "类型为债券基金、期限182天以内"),
        ("有没有不超10万、一年以内的债券基金", "类型为债券基金、起投100,000元以内、期限365天以内"),
        ("3个月以内能买的", "期限90天以内"),
        ("不超过五千的", "起投5,000元以内"),
        ("R2以内的产品", "风险R2以内"),
        ("风险等级不超过R3的", "风险R3以内"),
        ("5000元以内的", "起投5,000元以内"),
    ],
)
def test_parse_positive(text, expect_desc):
    assert parse_constraints(text).describe() == expect_desc


@pytest.mark.parametrize(
    "text",
    [
        "有什么产品推荐",
        "我能购买哪些产品",
        "R3以内的产品",  # 风险上限，不应误算成金额
        "一年以内的产品",  # 期限，不应误算成金额
    ],
)
def test_parse_no_amount_misdetection(text):
    assert parse_constraints(text).max_amount is None


def test_parse_risk_not_amount():
    c = parse_constraints("R3以内费率低的产品")
    assert c.max_risk_level == "R3"
    assert c.max_amount is None
    assert c.fee_low_sort is True


def test_parse_empty_message():
    assert parse_constraints("").empty
    assert parse_constraints("有什么产品").empty


def test_apply_type_filter():
    products = [_p(product_type="债券基金", pid=1), _p(product_type="股票基金", pid=2)]
    out = apply_constraints(products, parse_constraints("我只想购买债券基金"))
    assert [p.id for p in out] == [1]


def test_apply_amount_filter():
    products = [_p(min_amount="1000", pid=1), _p(min_amount="100000", pid=2)]
    out = apply_constraints(products, parse_constraints("5万以内的"))
    assert [p.id for p in out] == [1]


def test_apply_term_filter_and_demand_deposit():
    products = [_p(term_days=365, pid=1), _p(term_days=0, pid=2), _p(term_days=90, pid=3)]
    out = apply_constraints(products, parse_constraints("半年以内的"))
    # 活期（term 0/空）满足一切期限上限
    assert sorted(p.id for p in out) == [2, 3]


def test_apply_risk_cap():
    products = [_p(risk_level="R1", pid=1), _p(risk_level="R3", pid=2), _p(risk_level="R4", pid=3)]
    out = apply_constraints(products, parse_constraints("R3以内的"))
    assert sorted(p.id for p in out) == [1, 2]


def test_fee_low_is_sort_not_filter():
    products = [_p(fee="0.005", pid=1), _p(fee="0.001", pid=2), _p(fee="0.003", pid=3)]
    out = apply_constraints(products, parse_constraints("费率低的产品"))
    assert [p.id for p in out] == [2, 3, 1]


def test_combined_filters_are_and():
    products = [
        _p(product_type="债券基金", min_amount="1000", term_days=180, pid=1),
        _p(product_type="债券基金", min_amount="200000", term_days=180, pid=2),  # 金额超
        _p(product_type="债券基金", min_amount="1000", term_days=730, pid=3),  # 期限超
        _p(product_type="股票基金", min_amount="1000", term_days=180, pid=4),  # 类型不符
    ]
    out = apply_constraints(products, parse_constraints("一年以内5万以内的债券基金"))
    assert [p.id for p in out] == [1]


# ---------------------------------------------------------------------------
# 风险等级资格判断题解析（OQ-55 追加）："R4 我能买吗"是判断不是过滤
# ---------------------------------------------------------------------------
from app.service.purchasable_filter import parse_level_eligibility  # noqa: E402


@pytest.mark.parametrize(
    ("text", "expect"),
    [
        ("R4 风险等级的产品我能买吗", "R4"),
        ("我能买 R4 吗", "R4"),
        ("R5 的产品呢，我能买吗", "R5"),
        ("R5 的产品呢？", "R5"),  # 承接式追问，省略判定动词
        ("R4 呢？", "R4"),
        ("我的 R4 呢？", "R4"),
        ("我可以购买R3级产品吗", "R3"),
        ("R2 风险的产品适合我吗", "R2"),
    ],
)
def test_eligibility_positive(text, expect):
    assert parse_level_eligibility(text) == expect


@pytest.mark.parametrize(
    "text",
    [
        "R4 以内的产品有哪些",  # 过滤问法，不是判断题
        "R3 以下能买什么",  # 过滤+列举
        "有什么产品推荐",  # 无关
        "债券基金有哪些",  # 类型列举
        "",  # 空
    ],
)
def test_eligibility_negative(text):
    assert parse_level_eligibility(text) is None


def test_eligibility_and_filter_exclusive():
    # 判断题不应当同时被解析成风险过滤——"R4 风险等级的产品我能买吗"不带"以内"，
    # parse_constraints 本来就不匹配，双重保险验证两个解析器不抢话
    assert parse_constraints("R4 风险等级的产品我能买吗").max_risk_level is None
    assert parse_level_eligibility("R4 以内的产品我能买吗") is None  # 带"以内"算过滤
