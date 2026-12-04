"""画像研判（FR-204，OQ-25）：纯函数，输入客户数据，输出四个维度得分、总分与等级。

口径（全部可复现，不依赖外部服务）：
- 四个维度得分直接相加（满分 25/25/30/20，合计 0–100），不再乘一次权重（OQ-25，
  研判规则第十条原文的重复加权不采用）。
- 分档按研判规则第十一条：0–25 C1，26–40 C2，41–60 C3，61–80 C4，81–100 C5。
- 校验：张晓明（研判规则第十二条示例，2026 年 12 月实足 27 岁，年龄落 26–35 档 10 分）
  必须算出 63 分：维度一 17.5、维度二 17.5、维度三 8（C2→10 分，情绪化 -2，承受 10%→0）、
  维度四 20，合计 63.0。

规则文件要用到、但表里或行为数据里没有的字段，取值约定（确定、可复现）：
- 学历：表里没有该列。输入缺失时按"高中及以下"取 4 分（研判规则第三条保守原则，
  第十四条只对缺失信息下调，没有更低口径）。种子与示例里的本科学历由调用方显式传入。
- 持有产品类型复杂度：表里没有该列。缺失时按"仅银行存款"取 2 分。
- 交易频率：本期没有交易行为统计。缺失时按"低频（月均1-3次）"取 7 分——
  该档是表格的次低档，避免用中高档高估新客户。
- 历史收益：缺失时按"无历史记录"取 3 分。
- 情绪化交易扣分：需要交易流水行为分析，本期不做，一律 0；
  调用方（服务层或测试）可按标签显式传入负值（如张晓明的 FOMO 倾向 -2）。
- 亏损承受调整：本期没有专门字段，服务层从标签 max_loss_tolerance 映射，缺失按基准 0 分。
- 行为异常（维度四）：本期没有实时交易行为数据，一律按"无异常"取满分 20。
- 投资年限：investment_experience 为区间字符串（"1-3年"等），按下限年数映射；
  缺失时按第十四条"投资经验缺失给默认分"：该细项取 3 分。
- 年龄：由 birth_date 计算实足年龄（没过生日减 1 岁）。缺失时按最低档 3 分。

年龄熔断（FR-205 的标记部分）：年龄 < 18 或 > 80 时 age_fused=True，服务层据此置
need_manual_review=1；真正的交易拦截是适当性任务的事，这里只负责标记。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

# ---- 维度一：基础属性（满分 25）----


def age_score(age: int | None) -> int:
    if age is None:
        return 3  # 缺失按最低档（保守原则）
    if 18 <= age <= 25:
        return 8
    if 26 <= age <= 35:
        return 10
    if 36 <= age <= 45:
        return 9
    if 46 <= age <= 55:
        return 7
    if 56 <= age <= 65:
        return 5
    return 3  # 65 岁以上；18 岁以下最低档同为 3，熔断单独标记


_EDU_SCORES = {"高中及以下": 4, "大专": 6, "本科": 8, "硕士及以上": 10}

# 职业关键词 → 分值（研判规则 5.3）。按出现顺序匹配，"退休"先于"教师/医生"等专业技术岗，
# 因为规则里退休单独成档（4 分）。表里没有标准职业分类，只能按职业字符串关键词归类，
# 匹配不到时按"无固定职业"最低档 2 分（保守原则）。
_OCCUPATION_RULES: tuple[tuple[tuple[str, ...], int], ...] = (
    (("退休",), 4),
    (("公务员", "事业单位"), 10),
    (("国企", "上市公司"), 9),
    (("医生", "医师", "律师", "工程师", "教师", "产品经理", "算法", "程序员", "研究员", "会计", "设计师"), 8),
    (("个体",), 5),
    (("自由职业",), 5),
    (("无固定", "无业", "待业"), 2),
    (("员工", "职员", "专员", "经理", "主管", "销售", "运营", "行政", "文秘", "司机"), 6),
)


def education_score(education: str | None) -> int:
    if education is None:
        return _EDU_SCORES["高中及以下"]  # 缺失按最低档（保守原则）
    if education in _EDU_SCORES:
        return _EDU_SCORES[education]
    for name, score in _EDU_SCORES.items():
        if name in education:
            return score
    if "硕" in education or "博" in education or "MBA" in education.upper():
        return _EDU_SCORES["硕士及以上"]
    return _EDU_SCORES["高中及以下"]


def occupation_score(occupation: str | None) -> int:
    if not occupation:
        return 2  # 缺失按"无固定职业"最低档（保守原则）
    for keywords, score in _OCCUPATION_RULES:
        if any(k in occupation for k in keywords):
            return score
    return 2


def income_score(annual_income: Decimal | float | int | None) -> int:
    """家庭年收入（元）。缺失按 <10 万档 3 分（保守原则，与第十四条下调一档一致取低）。"""
    if annual_income is None:
        return 3
    v = float(annual_income)
    if v < 100_000:
        return 3
    if v < 300_000:
        return 5
    if v < 500_000:
        return 7
    if v < 1_000_000:
        return 8
    if v <= 3_000_000:
        return 9
    return 10


def assets_score(total_assets: Decimal | float | int | None) -> int:
    """可投资资产（元）。缺失按 <5 万档 2 分（保守原则）。"""
    if total_assets is None:
        return 2
    v = float(total_assets)
    if v < 50_000:
        return 2
    if v < 200_000:
        return 4
    if v < 500_000:
        return 6
    if v < 1_000_000:
        return 7
    if v <= 5_000_000:
        return 8
    if v <= 10_000_000:
        return 9
    return 10


def dimension_basic(*, age, education, occupation, annual_income, total_assets) -> float:
    """维度一 = 五个细项均值 ÷ 10 × 25（满分 25）。"""
    items = [
        age_score(age),
        education_score(education),
        occupation_score(occupation),
        income_score(annual_income),
        assets_score(total_assets),
    ]
    return sum(items) / len(items) / 10 * 25


# ---- 维度二：投资经验（满分 25）----

# 画像列 investment_experience 是区间字符串，按下限年数映射（保守取低）。
# 取值以 DDL ck_profile_exp 为准：0-1年/1-3年/3-5年/5-10年/10年以上
_EXPERIENCE_YEARS = {
    "0-1年": 0.5,
    "1-3年": 1.0,
    "3-5年": 3.0,
    "5-10年": 5.0,
    "10年以上": 10.0,
}


def experience_years_score(years: float | None) -> int:
    if years is None:
        return 3  # 第十四条：投资经验缺失给默认分 3
    if years == 0:
        return 2
    if years < 1:
        return 4
    if years < 3:
        return 6
    if years < 5:
        return 8
    if years < 10:
        return 9
    return 10


def parse_experience_years(investment_experience: str | None) -> float | None:
    """"1-3年" → 1.0（按下限，保守取低）；空值 → None（走缺失默认）。"""
    if not investment_experience:
        return None
    if investment_experience in _EXPERIENCE_YEARS:
        return _EXPERIENCE_YEARS[investment_experience]
    return None


_PRODUCT_COMPLEXITY_SCORES = {
    "银行存款": 2,
    "货币基金": 4,
    "纯债基金": 5,
    "混合基金": 7,
    "股票": 8,
    "期货期权私募": 10,
}


def product_complexity_score(product_type: str | None) -> int:
    """曾持有产品中风险最高的一档。缺失按"仅银行存款" 2 分（保守原则）。"""
    if not product_type:
        return 2
    return _PRODUCT_COMPLEXITY_SCORES.get(product_type, 2)


_TRADE_FREQ_SCORES = {"极低频": 5, "低频": 7, "中频": 8, "高频": 6}


def trade_frequency_score(frequency: str | None) -> int:
    """缺失按"低频" 7 分：次低档，避免用中高档高估新客户（表里没有交易行为统计）。"""
    if not frequency:
        return 7
    return _TRADE_FREQ_SCORES.get(frequency, 7)


def return_history_score(annual_return_pct: float | None) -> int:
    """近三年平均年化收益（百分数，如 6.5）。缺失按"无历史记录" 3 分。"""
    if annual_return_pct is None:
        return 3
    if annual_return_pct < -15:
        return 3
    if annual_return_pct < -5:
        return 4
    if annual_return_pct <= 5:
        return 6
    if annual_return_pct <= 15:
        return 8
    return 9


def dimension_experience(*, years, product_type=None, frequency=None, annual_return_pct=None) -> float:
    """维度二 = 四个细项均值 ÷ 10 × 25（满分 25）。"""
    items = [
        experience_years_score(years),
        product_complexity_score(product_type),
        trade_frequency_score(frequency),
        return_history_score(annual_return_pct),
    ]
    return sum(items) / len(items) / 10 * 25


# ---- 维度三：风险偏好（满分 30）----

# 问卷等级 → 本维度基础分（研判规则 7.1 按等级映射；
# 规则原文的分数区间是内部 20–100 分问卷口径，本项目问卷按 OQ-02 分档，故按等级映射）
_QUESTIONNAIRE_LEVEL_SCORES = {"C1": 5, "C2": 10, "C3": 15, "C4": 20, "C5": 25}


def questionnaire_part_score(risk_level_code: str | None) -> int:
    """问卷等级换算。没有问卷时按最低档 5 分（保守原则）。"""
    if not risk_level_code:
        return 5
    return _QUESTIONNAIRE_LEVEL_SCORES.get(risk_level_code, 5)


def loss_tolerance_adjustment(max_loss_tolerance: str | None) -> int:
    """自评最大可承受亏损 → 加/减分（7.3）。缺失按基准 0。"""
    table = {
        "不能承受任何亏损": -5,
        "5%以内": -2,
        "10%-20%": 0,
        "20%-40%": 3,
        "40%以上": 5,
    }
    if not max_loss_tolerance:
        return 0
    return table.get(max_loss_tolerance, 0)


def dimension_preference(*, risk_level_code=None, emotional_deduction: int = 0, max_loss_tolerance=None) -> float:
    """维度三 = 测评基础分 + 情绪化扣分 + 亏损承受调整，钳制到 [0, 30]。"""
    raw = (
        questionnaire_part_score(risk_level_code)
        + emotional_deduction
        + loss_tolerance_adjustment(max_loss_tolerance)
    )
    return float(min(30, max(0, raw)))


# ---- 维度四：行为异常（满分 20）----


def dimension_behavior(*, anomaly_count: int = 0, anomaly_levels: tuple[str, ...] = ()) -> float:
    """本期没有交易行为数据：默认无异常 20 分。传入异常计数以备将来接入（8.2 计分表）。"""
    if any(level == "高" for level in anomaly_levels):
        return 0.0
    mid = sum(1 for level in anomaly_levels if level == "中")
    low = sum(1 for level in anomaly_levels if level == "低")
    if anomaly_count == 0 and not anomaly_levels:
        return 20.0
    if mid >= 3:
        return 5.0
    if mid >= 1:
        return 10.0
    if low >= 1:
        return 15.0
    return 20.0


# ---- 综合 ----

# 分档（研判规则第十一条）：与问卷 OQ-02 分档（0–20 C1）不同，这里是 0–25 C1
JUDGE_BANDS: tuple[tuple[int, int, str], ...] = (
    (0, 25, "C1"),
    (26, 40, "C2"),
    (41, 60, "C3"),
    (61, 80, "C4"),
    (81, 100, "C5"),
)


def judge_level(score: int) -> str:
    for low, high, code in JUDGE_BANDS:
        if low <= score <= high:
            return code
    raise ValueError(f"研判总分超出 0–100: {score}")


def compute_age(birth_date: date | None, on_date: date) -> int | None:
    """实足年龄：没到生日减 1 岁。"""
    if birth_date is None:
        return None
    age = on_date.year - birth_date.year
    if (on_date.month, on_date.day) < (birth_date.month, birth_date.day):
        age -= 1
    return age


@dataclass(frozen=True)
class JudgeInput:
    """研判输入。所有字段的含义与缺失口径见模块 docstring。"""

    age: int | None = None
    education: str | None = None
    occupation: str | None = None
    annual_income: Decimal | float | int | None = None
    total_assets: Decimal | float | int | None = None
    experience_years: float | None = None
    product_type: str | None = None
    trade_frequency: str | None = None
    annual_return_pct: float | None = None
    risk_level_code: str | None = None  # 问卷等级（OQ-02 分档结果）
    emotional_deduction: int = 0  # 情绪化交易扣分，负值或 0
    max_loss_tolerance: str | None = None
    anomaly_count: int = 0
    anomaly_levels: tuple[str, ...] = ()


@dataclass(frozen=True)
class JudgeResult:
    dim_basic: float  # 维度一：基础属性（满分 25）
    dim_experience: float  # 维度二：投资经验（满分 25）
    dim_preference: float  # 维度三：风险偏好（满分 30）
    dim_behavior: float  # 维度四：行为异常（满分 20）
    total_score: int  # 四维直接相加，四舍五入到整数（OQ-25）
    level_code: str  # 第十一条分档
    age_fused: bool  # 年龄 < 18 或 > 80 熔断标记（FR-205）


def judge(inp: JudgeInput) -> JudgeResult:
    """画像研判纯函数：四维直接相加（OQ-25），按第十一条分档。"""
    d1 = dimension_basic(
        age=inp.age,
        education=inp.education,
        occupation=inp.occupation,
        annual_income=inp.annual_income,
        total_assets=inp.total_assets,
    )
    d2 = dimension_experience(
        years=inp.experience_years,
        product_type=inp.product_type,
        frequency=inp.trade_frequency,
        annual_return_pct=inp.annual_return_pct,
    )
    d3 = dimension_preference(
        risk_level_code=inp.risk_level_code,
        emotional_deduction=inp.emotional_deduction,
        max_loss_tolerance=inp.max_loss_tolerance,
    )
    d4 = dimension_behavior(anomaly_count=inp.anomaly_count, anomaly_levels=inp.anomaly_levels)
    # 总分：直接相加后四舍五入到整数（judge_score 列是 INTEGER）；63.0 → 63
    total = int(Decimal(str(d1 + d2 + d3 + d4)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return JudgeResult(
        dim_basic=d1,
        dim_experience=d2,
        dim_preference=d3,
        dim_behavior=d4,
        total_score=total,
        level_code=judge_level(total),
        age_fused=inp.age is not None and (inp.age < 18 or inp.age > 80),
    )
