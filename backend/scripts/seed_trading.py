"""持仓与交易流水种子（表设计第十节，D4）：约 130 条持仓、约 600 条近 90 天流水。

由 seed_data.seed_all 在客户、画像、风评、产品都写好之后调用，也可以单独运行：
    .venv/Scripts/python.exe scripts/seed_trading.py

规则（DR-02、表设计第十节）：
- 每位有画像的客户 2–6 条持仓，只买"在售"产品，产品等级不超过适当性矩阵允许的上限
  （含无收入且资产不足 1 万元时压到 R2 的熔断）；同一客户同一产品只有一条持仓。
- 流水落在 [今天-89 天, 今天-4 天]，只在工作日，一部分在 15:00 之前、一部分在 15:00 之后；
  申购的份额确认日按 15:00 截点算（15:00 前下一交易日，之后再顺延一个交易日）。
- 单笔金额不超过客户总资产的 120%；首笔交易晚于开户日；首笔申购晚于该客户最早一次风评。
- 全部为"已确认"，`monitored_at` 填成 `trade_time`（视为已监测，否则启动补偿会补跑并产生预警）。
- 持仓份额、成本、市值由流水推出：份额 = 申购份额之和 - 赎回份额之和；成本按平均成本法；
  市值 = 份额 × 产品最新净值。完全赎回的持仓记为"已清仓"。
- 幂等：流水按 transaction_no（SEED-客户id-序号）、持仓按 (customer_id, product_id) 比对，
  只写有变化的列。随机数种子由用户名固定，同一天重复运行结果完全相同；
  跨天运行时日期整体平移（与边界客户的风评日期同一口径）。
"""

from __future__ import annotations

import asyncio
import random
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.model.entities import (  # noqa: E402
    FinCustomerProfile,
    FinHoldings,
    FinProduct,
    FinRiskAssessment,
    FinTransaction,
    SysUser,
)
from app.model.enums import risk_rank  # noqa: E402
from app.service.suitability import get_matrix  # noqa: E402
from scripts.seed_data import Stats, _same, all_customers  # noqa: E402

WINDOW_DAYS = 89  # 最早交易日 = 今天 - 89 天（近 90 天）
END_GAP_DAYS = 4  # 最晚交易日 = 今天 - 4 天，保证份额确认日不晚于今天
CUTOFF = time(15, 0)

_VOLATILITY = {"R1": 0.0005, "R2": 0.002, "R3": 0.01, "R4": 0.02, "R5": 0.03}
_BANKS = ("工商银行", "招商银行", "建设银行", "中国银行", "平安银行")


def _q(value: Decimal | float | str, exp: str) -> Decimal:
    return Decimal(str(value)).quantize(Decimal(exp), rounding=ROUND_HALF_UP)


def next_trading_day(day: date) -> date:
    """下一个工作日（只跳过周末，不处理节假日，表设计 3.4）。"""
    d = day + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def confirm_date_for(trade_time: datetime) -> date:
    """15:00 前下一交易日确认，15:00 及之后再顺延一个交易日。"""
    first = next_trading_day(trade_time.date())
    return first if trade_time.time() < CUTOFF else next_trading_day(first)


def nav_at(product: FinProduct, day: date, today: date) -> Decimal:
    """历史净值：最新净值按预期收益率倒推，加少量按风险等级定的确定性波动。

    最新净值恰为 1.000000 的产品（货币基金、信托、保险、结构性存款等）净值恒定。
    """
    latest = Decimal(product.nav)
    if latest == Decimal("1.000000"):
        return latest
    days = max((today - day).days, 0)
    rng = random.Random(f"nav-{product.product_code}-{day.toordinal()}")
    growth = float(product.expected_return or 0) / 100 * (0.6 + 0.5 * random.Random(product.product_code).random())
    vol = _VOLATILITY[product.risk_level]
    value = float(latest) / (1 + growth * days / 365) * (1 + rng.uniform(-vol, vol))
    return _q(max(value, 0.01), "0.000001")


def _trade_time(rng: random.Random, day: date, *, after_cutoff: bool) -> datetime:
    if after_cutoff:
        minutes = rng.randint(15 * 60, 17 * 60 + 30)
    else:
        minutes = rng.randint(9 * 60 + 30, 14 * 60 + 58)
    return datetime.combine(day, time(minutes // 60, minutes % 60, rng.randint(0, 59)))


def _round_amount(amount: Decimal) -> Decimal:
    if amount >= 100_000:
        step = Decimal(1000)
    elif amount >= 5_000:
        step = Decimal(100)
    elif amount >= 200:
        step = Decimal(10)
    else:
        step = Decimal(1)
    return max((amount / step).to_integral_value(rounding=ROUND_HALF_UP) * step, Decimal(1))


@dataclass
class _Txn:
    customer_id: int
    product: FinProduct | None
    kind: str  # 申购 / 赎回 / 转账
    trade_time: datetime
    amount: Decimal
    shares: Decimal | None
    nav: Decimal | None
    fee: Decimal
    operator_id: int | None
    direction: str | None = None
    fund_channel: str = "账户"
    counterparty: tuple[str, str, str] | None = None


def _weekdays(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _plan_customer(
    rng: random.Random,
    *,
    customer_id: int,
    advisor_id: int,
    manager_id: int,
    name: str,
    level_code: str,
    income: Decimal,
    assets: Decimal,
    start: date,
    end: date,
    today: date,
    products: list[FinProduct],
) -> tuple[list[_Txn], dict[int, dict[str, Any]]]:
    matrix = get_matrix()
    cap = matrix.max_product_level[level_code]
    if income == 0 and assets < matrix.no_income_asset_below and risk_rank(cap) > risk_rank(matrix.no_income_cap):
        cap = matrix.no_income_cap
    eligible = [
        p
        for p in products
        if risk_rank(p.risk_level) <= risk_rank(cap) and Decimal(p.min_amount) <= assets * Decimal("0.1")
    ]
    days = _weekdays(start, end)
    buy_pool = days[: max(int(len(days) * 0.8), 3)]
    chosen = rng.sample(eligible, min(rng.choice((2, 3, 4, 4, 5, 5, 6, 6)), len(eligible)))

    # 资金分配：持仓总额不超过总资产的 90%
    budget = assets * Decimal(str(rng.uniform(0.35, 0.7)))
    weights = [rng.uniform(0.5, 1.5) for _ in chosen]
    total_w = sum(weights)
    totals = [
        max(Decimal(p.min_amount), _round_amount(budget * Decimal(str(w / total_w))))
        for p, w in zip(chosen, weights, strict=True)
    ]
    while len(chosen) > 2 and sum(totals) > assets * Decimal("0.9"):
        chosen.pop()
        totals.pop()

    txns: list[_Txn] = []
    holdings: dict[int, dict[str, Any]] = {}
    for product, total in zip(chosen, totals, strict=True):
        min_amount = Decimal(product.min_amount)
        k = max(1, min(rng.randint(2, 5), int(total // max(min_amount, Decimal(1)))))
        chunk = max(_round_amount(total / k), min_amount)
        buy_days = sorted(rng.sample(buy_pool, min(k, len(buy_pool))))
        bought_amount = Decimal(0)
        bought_shares = Decimal(0)
        shares = Decimal(0)
        events: list[_Txn] = []
        for day in buy_days:
            amount = min(chunk, assets * Decimal("1.2"))
            nav = nav_at(product, day, today)
            fee = _q(amount * Decimal(product.purchase_fee_rate) / 100, "0.01")
            got = _q((amount - fee) / nav, "0.0001")
            events.append(
                _Txn(customer_id, product, "申购", _trade_time(rng, day, after_cutoff=rng.random() < 0.45),
                     amount, got, nav, fee, advisor_id)
            )
            bought_amount += amount
            bought_shares += got
            shares += got
        # 赎回：约三分之一的持仓有一笔晚于全部申购的赎回，其中少数全部赎回（已清仓）
        later = [d for d in days if d > buy_days[-1] + timedelta(days=1)]
        if later and rng.random() < 0.35:
            day = rng.choice(later)
            nav = nav_at(product, day, today)
            full = rng.random() < 0.12
            sell = shares if full else _q(shares * _q(rng.uniform(0.2, 0.5), "0.01"), "0.0001")
            gross = sell * nav
            fee = _q(gross * Decimal(product.redeem_fee_rate) / 100, "0.01")
            amount = _q(gross - fee, "0.01")
            if sell > 0 and amount > 0:
                events.append(
                    _Txn(customer_id, product, "赎回", _trade_time(rng, day, after_cutoff=rng.random() < 0.45),
                         amount, sell, nav, fee, advisor_id)
                )
                shares -= sell
        txns.extend(events)
        cost = _q(shares * bought_amount / bought_shares, "0.01") if shares > 0 else Decimal("0.00")
        value = _q(shares * Decimal(product.nav), "0.01")
        holdings[product.id] = {
            "shares": shares,
            "frozen_shares": Decimal(0),
            "cost_amount": cost,
            "current_value": value,
            "profit_loss": value - cost,
            "profit_ratio": _q((value - cost) / cost * 100, "0.0001") if cost > 0 else Decimal("0.0000"),
            "status": "持有中" if shares > 0 else "已清仓",
            "first_buy_time": min(e.trade_time for e in events if e.kind == "申购"),
            "last_trade_time": max(e.trade_time for e in events),
        }

    # 转账：约八成客户有 2–6 笔；单笔不超过总资产的 30% 与 20 万元中的较小者，现金类不超过 2 万元
    if rng.random() < 0.8:
        account = "6217" + "".join(str(rng.randint(0, 9)) for _ in range(15))
        bank = rng.choice(_BANKS)
        own = rng.random() < 0.7
        counterparty = (account, f"{name}（本人{bank}账户）" if own else "刘国强", "中国大陆")
        ceiling = min(assets * Decimal("0.3"), Decimal(200_000))
        for _ in range(rng.randint(2, 6)):
            day = rng.choice(days)
            cash = rng.random() < 0.1
            upper = min(ceiling, Decimal(20_000)) if cash else ceiling
            amount = _round_amount(min(Decimal(str(rng.uniform(0.02, 1.0))) * ceiling, upper))
            txns.append(
                _Txn(customer_id, None, "转账", _trade_time(rng, day, after_cutoff=rng.random() < 0.4),
                     amount, None, None, Decimal("0.00"), manager_id,
                     direction=rng.choice(("转入", "转出")), fund_channel="现金" if cash else "账户",
                     counterparty=counterparty)
            )
    txns.sort(key=lambda t: t.trade_time)
    return txns, holdings


def _txn_values(t: _Txn) -> dict[str, Any]:
    transfer = t.kind == "转账"
    confirm_day = None if transfer else confirm_date_for(t.trade_time)
    return {
        "idempotency_key": None,
        "customer_id": t.customer_id,
        "product_id": None if t.product is None else t.product.id,
        "transaction_type": t.kind,
        "direction": t.direction,
        "fund_channel": t.fund_channel,
        "amount": t.amount,
        "shares": t.shares,
        "nav": t.nav,
        "fee": t.fee,
        "status": "已确认",
        "operator_id": t.operator_id,
        "counterparty_account": t.counterparty[0] if t.counterparty else None,
        "counterparty_name": t.counterparty[1] if t.counterparty else None,
        "counterparty_region": t.counterparty[2] if t.counterparty else None,
        "payer_name": None,
        "source": "种子数据",
        "trade_time": t.trade_time,
        "confirm_date": confirm_day,
        "confirm_time": t.trade_time if transfer else datetime.combine(confirm_day, time(9, 5)),
        "monitored_at": t.trade_time,
    }


def _sync(stats: Stats, table: str, row: Any, values: dict[str, Any]) -> None:
    dirty = False
    for col, val in values.items():
        if not _same(getattr(row, col), val):
            setattr(row, col, val)
            dirty = True
    stats.bump(table, "updated" if dirty else "unchanged")


async def seed_trading(session: AsyncSession, stats: Stats, users: dict[str, SysUser], today: date) -> None:
    products = list(
        (
            await session.scalars(
                select(FinProduct).where(FinProduct.status == "在售").order_by(FinProduct.product_code)
            )
        ).all()
    )
    if not products:
        raise RuntimeError("没有在售产品，请先运行 seed_products.py")

    customers = [c for c in all_customers(today) if c["profile"] is not None]
    ids = [users[c["user"]["username"]].id for c in customers]
    profiles = {
        p.customer_id: p
        for p in (
            await session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id.in_(ids)))
        ).all()
    }
    first_assessment = dict(
        (
            await session.execute(
                select(FinRiskAssessment.customer_id, func.min(FinRiskAssessment.assessment_date))
                .where(FinRiskAssessment.customer_id.in_(ids))
                .group_by(FinRiskAssessment.customer_id)
            )
        ).all()
    )

    plans: dict[int, tuple[list[_Txn], dict[int, dict[str, Any]]]] = {}
    for c in customers:
        user = users[c["user"]["username"]]
        profile = profiles[user.id]
        # 首笔交易晚于开户日，首笔申购晚于最早一次风评（DR-02）
        start = max(
            today - timedelta(days=WINDOW_DAYS),
            (user.open_date or date.min) + timedelta(days=1),
            first_assessment[user.id] + timedelta(days=1),
        )
        end = today - timedelta(days=END_GAP_DAYS)
        if start > end:
            continue
        plans[user.id] = _plan_customer(
            random.Random(f"wealth-seed-trading-{user.username}"),
            customer_id=user.id,
            advisor_id=profile.advisor_id,
            manager_id=profile.manager_id,
            name=user.real_name,
            level_code=profile.risk_level_code,
            income=profile.annual_income or Decimal(0),
            assets=profile.total_assets or Decimal(0),
            start=start,
            end=end,
            today=today,
            products=products,
        )

    # 流水：按客户内的时间顺序编号
    existing_txn = {
        t.transaction_no: t
        for t in (
            await session.scalars(select(FinTransaction).where(FinTransaction.transaction_no.like("SEED-%")))
        ).all()
    }
    for customer_id, (txns, _) in plans.items():
        for n, t in enumerate(txns, start=1):
            no = f"SEED-{customer_id}-{n:03d}"
            values = _txn_values(t)
            row = existing_txn.get(no)
            if row is None:
                session.add(FinTransaction(transaction_no=no, **values))
                stats.bump("fin_transaction", "inserted")
            else:
                _sync(stats, "fin_transaction", row, values)
    await session.flush()

    # 持仓
    existing_hold = {
        (h.customer_id, h.product_id): h
        for h in (await session.scalars(select(FinHoldings).where(FinHoldings.customer_id.in_(list(plans))))).all()
    }
    for customer_id, (_, holdings) in plans.items():
        for product_id, values in holdings.items():
            row = existing_hold.get((customer_id, product_id))
            if row is None:
                session.add(FinHoldings(customer_id=customer_id, product_id=product_id, **values))
                stats.bump("fin_holdings", "inserted")
            else:
                _sync(stats, "fin_holdings", row, values)
    await session.flush()


async def main() -> int:
    from app.core.database import close_redis, dispose_engines, get_sessionmaker

    try:
        async with get_sessionmaker()() as session:
            async with session.begin():
                stats = Stats()
                users = {u.username: u for u in (await session.scalars(select(SysUser))).all()}
                await seed_trading(session, stats, users, date.today())
        for table, c in stats.counts.items():
            print(f"{table:18s} 新增 {c['inserted']:4d}  更新 {c['updated']:4d}  未变 {c['unchanged']:4d}")
        print("持仓与流水有变化，已提交。" if stats.changed else "持仓与流水与库中一致，没有任何改动。")
        return 0
    finally:
        await dispose_engines()
        await close_redis()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
