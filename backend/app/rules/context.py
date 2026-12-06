"""规则输入：本笔交易、历史流水、客户属性、关联账户（架构 4.5）。

RuleContext 由 RiskEngine 预先从库里组装好，规则只读它、不查库，所以单元测试可以直接构造（FR-601）。

时间窗口的统一口径（risk_rules.yaml 开头）：
- "N 个自然日内"：交易日期在 [当日 − (N−1), 当日]，见 in_days；
- "N 小时内"：精确时长，见 in_hours；
- history 只含本笔交易时间及以前、未撤单未失败的流水，不含本笔。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

TRANSFER = "转账"
PURCHASE = "申购"
REDEEM = "赎回"
IN = "转入"
OUT = "转出"
CASH = "现金"


@dataclass(frozen=True)
class TxnView:
    """规则用到的流水字段（fin_transaction 的子集）。赎回受理时 amount 为空。"""

    id: int
    customer_id: int
    transaction_type: str
    trade_time: datetime
    amount: Decimal | None = None
    shares: Decimal | None = None
    product_id: int | None = None
    direction: str | None = None
    fund_channel: str = "账户"
    counterparty_account: str | None = None
    counterparty_region: str | None = None
    payer_name: str | None = None

    @property
    def is_in(self) -> bool:
        return self.transaction_type == TRANSFER and self.direction == IN

    @property
    def is_out(self) -> bool:
        return self.transaction_type == TRANSFER and self.direction == OUT

    @property
    def day(self) -> date:
        return self.trade_time.date()


@dataclass(frozen=True)
class CustomerView:
    """客户属性：sys_user 加 fin_customer_profile。画像不存在时画像字段取空。"""

    customer_id: int
    real_name: str | None = None
    birth_date: date | None = None
    open_date: date | None = None
    annual_income: Decimal | None = None
    is_pep: bool = False
    identity_changed_at: datetime | None = None


@dataclass(frozen=True)
class AccountView:
    """同证件号的客户账户（RW-007），含本人。"""

    customer_id: int
    open_date: date | None
    close_time: datetime | None


@dataclass(frozen=True)
class RuleContext:
    txn: TxnView
    customer: CustomerView
    history: tuple[TxnView, ...] = ()
    same_id_accounts: tuple[AccountView, ...] = ()
    # 同证件号或同手机号的其他客户，向本笔同一对手方账号的转出（RW-018），时间不晚于本笔
    linked_outflows: tuple[TxnView, ...] = field(default=())

    @property
    def amount(self) -> Decimal:
        """本笔金额。只给按金额判断的规则用，引擎已保证此时不为空。"""
        if self.txn.amount is None:
            raise ValueError("本笔交易金额为空，按金额判断的规则应已跳过")
        return self.txn.amount

    @property
    def now(self) -> datetime:
        return self.txn.trade_time

    @property
    def today(self) -> date:
        return self.txn.trade_time.date()

    def all_txns(self) -> tuple[TxnView, ...]:
        """历史加本笔，按交易时间、编号排序。"""
        return tuple(sorted((*self.history, self.txn), key=lambda t: (t.trade_time, t.id)))

    def in_days(self, days: int, txns: Iterable[TxnView] | None = None) -> list[TxnView]:
        """N 个自然日内（含当日）的流水；txns 不传时取历史加本笔。"""
        start = self.today - timedelta(days=days - 1)
        source = self.all_txns() if txns is None else txns
        return [t for t in source if start <= t.day and t.trade_time <= self.now]

    def in_hours(self, hours: int, txns: Iterable[TxnView] | None = None) -> list[TxnView]:
        start = self.now - timedelta(hours=hours)
        source = self.all_txns() if txns is None else txns
        return [t for t in source if start <= t.trade_time <= self.now]


def total(txns: Iterable[TxnView]) -> Decimal:
    """金额合计，金额为空（未确认的赎回）的不计。"""
    return sum((t.amount for t in txns if t.amount is not None), Decimal(0))


def age_on(birth: date, day: date) -> int:
    years = day.year - birth.year
    if (day.month, day.day) < (birth.month, birth.day):
        years -= 1
    return years
