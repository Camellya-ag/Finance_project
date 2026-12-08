"""可购产品的用户约束解析与过滤（2026-12-08，决策记录顺延编号）。

口径：
- 解析是纯规则、不进 LLM、不拼 SQL——约束值只用于 Python 侧比较和参数化查询，
  与 sql_guard 无涉；产品名、数字仍全部由服务端算出。
- 过滤条件之间的语义是 AND；每个维度只取用户表达里能确定的部分，拿不准就不过滤。
- "费率低"这类没有明确阈值的表达是排序语义（升序），不是过滤。
- 数字解析支持中文计数：万=×10000、千=×1000、百=×100；"5万""5000""五千"同效。
- 期限统一折算成天：年=×365、月=×30、周=×7，产品 term_days 为空（活期/无固定期限）视
  为 0 天，天然满足一切"X 以内"的期限上限。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

# 产品类型同义词 → 数据库 product_type 取值（与种子数据对齐，2026-12-08 库内共 8 类）
TYPE_SYNONYMS: dict[str, str] = {
    "债基": "债券基金",
    "债券型": "债券基金",
    "债券": "债券基金",
    "股基": "股票基金",
    "股票型": "股票基金",
    "股票": "股票基金",
    "混合型": "混合基金",
    "混合": "混合基金",
    "货基": "货币基金",
    "货币型": "货币基金",
    "货币": "货币基金",
    "理财": "银行理财",
    "结构性存款": "结构性存款",
    "结构存款": "结构性存款",
    "保险": "保险产品",
    "信托": "信托产品",
    # 全写直接命中（放最后不影响，匹配时先查全写表）
    "债券基金": "债券基金",
    "股票基金": "股票基金",
    "混合基金": "混合基金",
    "货币基金": "货币基金",
    "银行理财": "银行理财",
    "保险产品": "保险产品",
    "信托产品": "信托产品",
}

_TYPE_KEYS = sorted(TYPE_SYNONYMS, key=len, reverse=True)

_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

_UNIT_MULTIPLIER = {"万": Decimal("10000"), "千": Decimal("1000"), "百": Decimal("100")}

# 金额约束：「5万以内/不超过10万/5千以下/最多1万/5000元以内」。
# 判定规则（避免把"R3以内""一年以内"误当金额）：
# - 数字必须带 万/千/百 量级或"元"单位，或者紧跟在 不超过/最多/小于 等动词后；
# - 裸数字（无单位）不匹配，因为分不清金额还是数量/期限/等级。
_NUM = r"(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十]+)"
_AMOUNT_RE = re.compile(
    rf"(?:不超过|不超|不多于|最多|最高|小于|低于)\s*(?P<numA>{_NUM})\s*(?P<unitA>[万百千])?\s*元?"
    rf"|(?<![A-Za-z0-9零一二两三四五六七八九十天日月年])(?P<numB>{_NUM})\s*(?P<unitB>[万百千])\s*元?\s*(?:以内|之内|以下|以里|左右|上下)"
    rf"|(?<![A-Za-z0-9零一二两三四五六七八九十天日月年])(?P<numC>\d+(?:\.\d+)?)\s*元\s*(?:以内|之内|以下|以里)"
)

# 期限约束：「一年以内/3个月内/不超过两年/半年以下/180天以内」
_TERM_RE = re.compile(
    r"(?:(?P<num>\d+(?:\.\d+)?|[零一二两三四五六七八九十]+)\s*(?P<unit>年|个月|月|周|天|日)\s*(?:以内|之内|以下|不超|不超过|不多于))"
    r"|(?:(?P<num2>半)\s*(?P<unit2>年|个月|月)\s*(?:以内|之内|以下))"
)

# 风险约束：「R2以内/R3以下/风险不超过R3」
_RISK_CAP_RE = re.compile(
    r"[Rr]([1-5])\s*(?:以内|之内|以下)|风险(?:等级)?\s*(?:不超过|不超|不高于|最高|最多)\s*[Rr]([1-5])"
)

_FEE_LOW_WORDS = ("费率低", "费率便宜", "手续费低", "费用低", "费率优惠")


def _cn_to_int(text: str) -> int | None:
    """极简中文数字（≤99）：十/十五/二十/二十五/五/两。"""
    if not text:
        return None
    if text.isdigit():
        return int(text)
    total = 0
    rest = text
    if "十" in rest:
        left, _, right = rest.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        total = tens * 10 + ones
        return total if total else None
    if len(rest) == 1 and rest in _CN_DIGITS:
        return _CN_DIGITS[rest]
    return None


def _parse_number(num: str | None, unit: str | None) -> Decimal | None:
    if num is None:
        return None
    try:
        value = Decimal(num)
    except Exception:  # noqa: BLE001 - 非阿拉伯数字走中文解析
        cn = _cn_to_int(num)
        if cn is None:
            return None
        value = Decimal(cn)
    if unit in _UNIT_MULTIPLIER:
        value *= _UNIT_MULTIPLIER[unit]
    return value


_TERM_UNIT_DAYS = {"年": 365, "个月": 30, "月": 30, "周": 7, "天": 1, "日": 1}


@dataclass(frozen=True)
class PurchasableConstraints:
    """用户表达里的结构化约束；全部为 None/空表示无约束（原行为）。"""

    product_type: str | None = None
    max_amount: Decimal | None = None  # 起投金额上限（元）
    max_term_days: int | None = None  # 期限上限（天）
    max_risk_level: str | None = None  # 风险等级上限（含），如 "R3"
    fee_low_sort: bool = False  # "费率低"：按费率升序排序
    matched_terms: tuple[str, ...] = field(default_factory=tuple)  # 命中的原文片段，供链路追溯

    @property
    def has_filter(self) -> bool:
        return any(
            x is not None for x in (self.product_type, self.max_amount, self.max_term_days, self.max_risk_level)
        )

    @property
    def empty(self) -> bool:
        return not self.has_filter and not self.fee_low_sort

    def describe(self) -> str:
        parts: list[str] = []
        if self.product_type:
            parts.append(f"类型为{self.product_type}")
        if self.max_amount is not None:
            parts.append(f"起投{self.max_amount:,.0f}元以内")
        if self.max_term_days is not None:
            parts.append(f"期限{self.max_term_days}天以内")
        if self.max_risk_level:
            parts.append(f"风险{self.max_risk_level}以内")
        return "、".join(parts)


def parse_constraints(message: str) -> PurchasableConstraints:
    """从用户原话解析约束。纯函数，任何解析失败都退化为无约束而不是报错。"""
    if not message:
        return PurchasableConstraints()
    matched: list[str] = []

    product_type: str | None = None
    for key in _TYPE_KEYS:
        if key in message:
            product_type = TYPE_SYNONYMS[key]
            matched.append(key)
            break

    max_amount: Decimal | None = None
    amount_hit = _AMOUNT_RE.search(message)
    if amount_hit:
        num = amount_hit.group("numA") or amount_hit.group("numB") or amount_hit.group("numC")
        unit = amount_hit.group("unitA") or amount_hit.group("unitB")
        max_amount = _parse_number(num, unit)
        if max_amount is not None:
            matched.append(amount_hit.group(0))

    max_term_days: int | None = None
    term_hit = _TERM_RE.search(message)
    if term_hit:
        raw = term_hit.group("num")
        unit = term_hit.group("unit")
        if raw is None:  # 「半年以内」分支
            raw = "0.5"
            unit = term_hit.group("unit2")
        days = _TERM_UNIT_DAYS.get(unit or "", 0)
        value = _parse_number(raw, None)
        if value is not None and days:
            max_term_days = int(value * days)
            matched.append(term_hit.group(0))

    max_risk_level: str | None = None
    risk_hit = _RISK_CAP_RE.search(message)
    if risk_hit:
        digit = risk_hit.group(1) or risk_hit.group(2)
        if digit:
            max_risk_level = f"R{digit}"
            matched.append(risk_hit.group(0))

    fee_low_sort = any(w in message for w in _FEE_LOW_WORDS)
    if fee_low_sort:
        matched.append("费率低")

    return PurchasableConstraints(
        product_type=product_type,
        max_amount=max_amount,
        max_term_days=max_term_days,
        max_risk_level=max_risk_level,
        fee_low_sort=fee_low_sort,
        matched_terms=tuple(matched),
    )


def _risk_num(level: str | None) -> int:
    if level and len(level) == 2 and level[0] in "Rr" and level[1].isdigit():
        return int(level[1])
    return 99  # 无法解析的等级视为最高，不过滤掉但排最后/被上限排除


def apply_constraints(products: list[Any], constraints: PurchasableConstraints) -> list[Any]:
    """在适当性结果之上应用用户约束。products 是 FinProduct ORM 对象列表。"""
    out = list(products)
    if constraints.product_type:
        out = [p for p in out if p.product_type == constraints.product_type]
    if constraints.max_amount is not None:
        cap = constraints.max_amount
        out = [p for p in out if p.min_amount is not None and Decimal(str(p.min_amount)) <= cap]
    if constraints.max_term_days is not None:
        cap_days = constraints.max_term_days
        out = [p for p in out if (p.term_days or 0) <= cap_days]
    if constraints.max_risk_level:
        cap_num = _risk_num(constraints.max_risk_level)
        out = [p for p in out if _risk_num(p.risk_level) <= cap_num]
    if constraints.fee_low_sort:
        def _fee_key(p: Any) -> tuple[Decimal, Any]:
            fee = Decimal(str(p.purchase_fee_rate)) if p.purchase_fee_rate is not None else Decimal("999")
            return (fee, p.id)

        out.sort(key=_fee_key)
    return out
