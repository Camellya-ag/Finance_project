"""20 条 RW 规则各 1 个刚好触发、1 个刚好不触发（FR-601，共 40 例），另加配置与三方映射的一致性检查。

规则只读 RuleContext、不查库，这里直接构造上下文，不连数据库。本笔交易时间统一为 T（2026-12-04 14:00）。
"""

from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from app.rules import (
    RULE_IDS,
    AccountView,
    CustomerView,
    RuleContext,
    TxnView,
    evaluate_rules,
    get_rule,
    get_rule_mapping,
    get_rules_config,
    registered_rule_ids,
)

T = datetime(2026, 12, 4, 14, 0, 0)
D = T.date()
CID = 1000
_ids = itertools.count(1)


def tx(kind: str = "申购", amount: str | None = "1000", at: datetime = T, **kw) -> TxnView:
    """kind：申购 / 赎回 / 转入 / 转出。"""
    if kind in ("转入", "转出"):
        kw.setdefault("counterparty_account", "6222000000000001")
        base = {"transaction_type": "转账", "direction": kind}
    else:
        kw.setdefault("product_id", 7)
        base = {"transaction_type": kind}
    return TxnView(
        id=next(_ids),
        customer_id=kw.pop("customer_id", CID),
        trade_time=at,
        amount=None if amount is None else Decimal(amount),
        **base,
        **kw,
    )


def ctx(current: TxnView, history=(), *, same_id=(), linked=(), **customer) -> RuleContext:
    customer.setdefault("real_name", "张三")
    return RuleContext(
        txn=current,
        customer=CustomerView(customer_id=CID, **customer),
        history=tuple(history),
        same_id_accounts=tuple(same_id),
        linked_outflows=tuple(linked),
    )


def days(n: float) -> timedelta:
    return timedelta(days=n)


def hours(n: float) -> timedelta:
    return timedelta(hours=n)


def acct(i: int) -> str:
    return f"62220000000{i:05d}"


def opened(*day_offsets: int) -> list[AccountView]:
    return [AccountView(CID + i, D - days(off), None) for i, off in enumerate(day_offsets)]


def years_before(day: date, years: int) -> date:
    return day.replace(year=day.year - years)


def spread_in(n: int) -> list[TxnView]:
    """n 个不同来源账户、5 个自然日内的转入（RW-004）。"""
    return [tx("转入", "50000", T - days(i * 0.8), counterparty_account=acct(i)) for i in range(n)]


def big_in_then_out() -> list[TxnView]:
    """48 小时前转入 10 万，之后向 4 个不同账户各转出 1 万（RW-005）。"""
    outs = [tx("转出", "10000", T - hours(40 - i), counterparty_account=acct(i)) for i in range(1, 5)]
    return [tx("转入", "100000", T - hours(48), counterparty_account=acct(90)), *outs]


def linked_out() -> list[TxnView]:
    """另外两个关联客户 7 天内各向 acct(8) 转出 10 万（RW-018）。"""
    return [
        tx("转出", "100000", T - days(n), counterparty_account=acct(8), customer_id=CID + n) for n in (1, 2)
    ]


def night_in(*amounts: str) -> list[TxnView]:
    """12 月 1 日起每天 21:00 一笔转入（RW-019）。"""
    return [tx("转入", a, datetime(2026, 12, 1 + i, 21, 0)) for i, a in enumerate(amounts)]


# ---------------------------------------------------------------------------
# 每条规则一对用例：(编号, 是否应触发, 上下文工厂)
# ---------------------------------------------------------------------------
CASES = [
    # RW-001 当日现金合计 ≥ 5 万
    ("RW-001", True, lambda: ctx(tx("申购", "20000", fund_channel="现金"),
                                 [tx("申购", "30000", T - hours(2), fund_channel="现金")])),
    ("RW-001", False, lambda: ctx(tx("申购", "19999.99", fund_channel="现金"),
                                  [tx("申购", "30000", T - hours(2), fund_channel="现金")])),
    # RW-002 7 天内低于标准的交易 ≥ 20 笔且合计 ≥ 10 万（不触发：19 笔、合计 10.07 万）
    ("RW-002", True, lambda: ctx(tx("申购", "5000"), [tx("申购", "5000", T - hours(7 * i)) for i in range(1, 20)])),
    ("RW-002", False, lambda: ctx(tx("申购", "5300"), [tx("申购", "5300", T - hours(7 * i)) for i in range(1, 19)])),
    # RW-003 转入后 24 小时内转出 ≥ 90% 且 ≥ 5 万
    ("RW-003", True, lambda: ctx(tx("转出", "90000"), [tx("转入", "100000", T - hours(23))])),
    ("RW-003", False, lambda: ctx(tx("转出", "89999.99"), [tx("转入", "100000", T - hours(23))])),
    # RW-004 5 天内 ≥ 5 个来源账户转入，转出 ≥ 20 万且集中到同一对手方
    ("RW-004", True, lambda: ctx(tx("转出", "200000", counterparty_account=acct(99)), spread_in(5))),
    ("RW-004", False, lambda: ctx(tx("转出", "200000", counterparty_account=acct(99)), spread_in(4))),
    # RW-005 单笔转入 ≥ 10 万后 72 小时内向 ≥ 5 个账户转出（不触发：本笔与第 4 个账户相同，只有 4 个）
    ("RW-005", True, lambda: ctx(tx("转出", "10000", counterparty_account=acct(5)), big_in_then_out())),
    ("RW-005", False, lambda: ctx(tx("转出", "10000", counterparty_account=acct(4)), big_in_then_out())),
    # RW-006 当日交易额 ≥ 年收入 × 3 且 ≥ 10 万（年收入 5 万 → 15 万）
    ("RW-006", True, lambda: ctx(tx("申购", "150000"), annual_income=Decimal("50000"))),
    ("RW-006", False, lambda: ctx(tx("申购", "149999.99"), annual_income=Decimal("50000"))),
    # RW-007 同一证件任意 30 个自然日内开户 ≥ 3 次（不触发：首尾相隔 30 天，跨了 31 个自然日）
    ("RW-007", True, lambda: ctx(tx("申购", "1000"), same_id=opened(0, 15, 29))),
    ("RW-007", False, lambda: ctx(tx("申购", "1000"), same_id=opened(0, 15, 30))),
    # RW-008 0:00–6:00 单笔 ≥ 10 万，之前 90 天同时段无交易
    ("RW-008", True, lambda: ctx(tx("申购", "100000", datetime(2026, 12, 4, 5, 59, 59)))),
    ("RW-008", False, lambda: ctx(tx("申购", "100000", datetime(2026, 12, 4, 6, 0, 0)))),
    # RW-009 30 天内 ≥ 5 笔"标准线 − 1"
    ("RW-009", True, lambda: ctx(tx("申购", "49999"), [tx("申购", "49999", T - days(5 * i)) for i in range(1, 5)])),
    ("RW-009", False, lambda: ctx(tx("申购", "49999"), [tx("申购", "49999", T - days(5 * i)) for i in range(1, 4)])),
    # RW-010 与同一对手方双向往来 ≥ 3 次且净额 < 20%
    ("RW-010", True, lambda: ctx(tx("转出", "1000", counterparty_account=acct(7)),
                                 [tx("转入", "10000", T - days(3), counterparty_account=acct(7)),
                                  tx("转出", "10000", T - days(2), counterparty_account=acct(7))])),
    ("RW-010", False, lambda: ctx(tx("转出", "10000", counterparty_account=acct(7)),
                                  [tx("转入", "10000", T - days(3), counterparty_account=acct(7))])),
    # RW-011 对手方在 FATF/OFAC 名单且金额 ≥ 1 万
    ("RW-011", True, lambda: ctx(tx("转出", "10000", counterparty_region="伊朗"))),
    ("RW-011", False, lambda: ctx(tx("转出", "9999.99", counterparty_region="伊朗"))),
    # RW-012 同一产品 30 天内 3 轮申赎，每轮持有 < 7 天；本笔是金额为空的赎回（按笔数判断，不跳过）
    ("RW-012", True, lambda: ctx(tx("赎回", None, shares=Decimal("100")),
                                 [tx("申购", "1000", T - days(20)), tx("赎回", "1000", T - days(14)),
                                  tx("申购", "1000", T - days(12)), tx("赎回", "1000", T - days(6)),
                                  tx("申购", "1000", T - days(6) - hours(23))])),
    ("RW-012", False, lambda: ctx(tx("赎回", None, shares=Decimal("100")),
                                  [tx("申购", "1000", T - days(20)), tx("赎回", "1000", T - days(14)),
                                   tx("申购", "1000", T - days(12)), tx("赎回", "1000", T - days(6)),
                                   tx("申购", "1000", T - days(7))])),
    # RW-013 PEP 且单笔 ≥ 20 万（无历史：没有"新增境外对手方"和"模式变化"）
    ("RW-013", True, lambda: ctx(tx("申购", "200000"), is_pep=True)),
    ("RW-013", False, lambda: ctx(tx("申购", "199999.99"), is_pep=True)),
    # RW-014 申购付款户名不是本人且 ≥ 5 万
    ("RW-014", True, lambda: ctx(tx("申购", "50000", payer_name="王五"))),
    ("RW-014", False, lambda: ctx(tx("申购", "49999.99", payer_name="王五"))),
    # RW-015 身份信息变更后 72 小时内单笔 ≥ 10 万
    ("RW-015", True, lambda: ctx(tx("申购", "100000"), identity_changed_at=T - hours(72))),
    ("RW-015", False, lambda: ctx(tx("申购", "100000"), identity_changed_at=T - hours(72) - timedelta(seconds=1))),
    # RW-016 ≥ 65 岁单笔转出 ≥ 10 万且超过 12 个月月均 3 倍（不触发：明天才满 65 岁）
    ("RW-016", True, lambda: ctx(tx("转出", "100000"), birth_date=years_before(D, 65))),
    ("RW-016", False, lambda: ctx(tx("转出", "100000"), birth_date=years_before(D + days(1), 65))),
    # RW-017 开户日起 30 个自然日内单笔 ≥ 20 万
    ("RW-017", True, lambda: ctx(tx("申购", "200000"), open_date=D - days(29))),
    ("RW-017", False, lambda: ctx(tx("申购", "200000"), open_date=D - days(30))),
    # RW-018 同证件/手机号的 3 个账户 7 天内转入同一账户合计 ≥ 30 万
    ("RW-018", True, lambda: ctx(tx("转出", "100000", counterparty_account=acct(8)), linked=linked_out())),
    ("RW-018", False, lambda: ctx(tx("转出", "99999.99", counterparty_account=acct(8)), linked=linked_out())),
    # RW-019 7 天内夜间小额入金（每笔 < 5000），本笔大额出金（不触发：有一笔入金正好 5000）
    ("RW-019", True, lambda: ctx(tx("转出", "50000"), night_in("4999.99", "4999.99", "4999.99"))),
    ("RW-019", False, lambda: ctx(tx("转出", "50000"), night_in("4999.99", "5000"))),
    # RW-020 对手方注册地在离岸金融中心且 ≥ 10 万
    ("RW-020", True, lambda: ctx(tx("转出", "100000", counterparty_region="开曼群岛"))),
    ("RW-020", False, lambda: ctx(tx("转出", "99999.99", counterparty_region="开曼群岛"))),
]


@pytest.mark.parametrize(
    ("rule_id", "expected", "make"),
    CASES,
    ids=[f"{rid}-{'触发' if hit else '不触发'}" for rid, hit, _ in CASES],
)
def test_rule_boundary(rule_id: str, expected: bool, make) -> None:
    rule = get_rule(rule_id)
    result = evaluate_rules(make(), [rule])
    hit_ids = [h.rule_id for h in result.hits]
    assert (rule_id in hit_ids) is expected, result
    if expected:
        h = result.hits[0]
        assert h.rule_name == get_rules_config().spec(rule_id).name and h.detail
        assert "6222" not in h.detail  # 账号不出现全号


def test_cases_cover_every_rule_once_each_way() -> None:
    pairs = sorted((rid, hit) for rid, hit, _ in CASES)
    assert pairs == sorted((rid, hit) for rid in RULE_IDS for hit in (True, False))


def test_config_registry_and_mapping_consistent() -> None:
    """yaml 里 20 条规则、注册表 20 个策略类一一对应；三方映射里 20 条 RW 各一次，25 条 ST 各归一处。"""
    cfg = get_rules_config()
    assert registered_rule_ids() == list(RULE_IDS) == sorted(cfg.rules)
    mapping = get_rule_mapping()
    assert sorted(mapping["rw"]) == list(RULE_IDS)
    st_mapped = [st["code"] for item in mapping["rw"].values() for st in item["st"]]
    st_all = st_mapped + list(mapping["st_not_implemented"])
    assert sorted(st_all) == [f"ST-{i:02d}" for i in range(1, 26)]
    r_codes = sorted({r["code"] for item in mapping["rw"].values() for r in item["r"]})
    assert r_codes == ["R001", "R002", "R003", "R004"]
