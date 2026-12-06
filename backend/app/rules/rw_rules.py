"""20 条 RW 规则（《反洗钱可疑交易识别规则》V2.1，OQ-05、OQ-41）。每条一个策略类，阈值都从 risk_rules.yaml 读。

共同口径（risk_rules.yaml 开头也写了）：
- 只在本笔交易本身构成规则条件的一部分时判定。例如 RW-001 只在本笔是现金类时判定，RW-003 只在本笔是转出时判定，
  避免一笔不相关的交易把早已存在的情况再报一次。
- "低于报告标准"按资金渠道取标准线：现金 5 万，其余 20 万（report_standards）。
- 命中依据 detail 已脱敏：对手方账号只留后 4 位，付款人只留姓。
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import date, timedelta
from decimal import Decimal

from app.core.mask import mask_name
from app.rules.base import BaseRiskRule, RuleHit, register
from app.rules.config import norm_region
from app.rules.context import CASH, PURCHASE, REDEEM, TRANSFER, RuleContext, TxnView, age_on, total


def money(value: Decimal) -> str:
    return f"{value:,.2f}"


def tail(account: str | None) -> str:
    return (account or "")[-4:] or "无"


def pct(value: Decimal) -> str:
    return f"{value:.0%}"


# ---------------------------------------------------------------------------
# 大额与现金
# ---------------------------------------------------------------------------
@register
class RW001(BaseRiskRule):
    """大额现金交易：当日现金类交易合计 ≥ 5 万。"""

    rule_id = "RW-001"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        if ctx.txn.fund_channel != CASH:
            return None
        cash = [t for t in ctx.in_days(1) if t.fund_channel == CASH]
        amount = total(cash)
        if amount < self.spec.dec("daily_cash_min"):
            return None
        return self.hit(f"当日现金类交易 {len(cash)} 笔，合计 {money(amount)} 元", [t.id for t in cash])


@register
class RW002(BaseRiskRule):
    """频繁小额：7 个自然日内低于报告标准的交易 ≥ 20 笔且合计 ≥ 10 万。按笔数判断，金额为空的本笔照常计入笔数。"""

    rule_id = "RW-002"
    uses_amount = False

    def _small(self, t: TxnView) -> bool:
        return t.amount is None or t.amount < self.config.report_standard(t.fund_channel)

    def match(self, ctx: RuleContext) -> RuleHit | None:
        if not self._small(ctx.txn):
            return None
        days = self.spec.integer("window_days")
        small = [t for t in ctx.in_days(days) if self._small(t)]
        amount = total(small)
        if len(small) < self.spec.integer("min_count") or amount < self.spec.dec("min_total"):
            return None
        return self.hit(
            f"{days} 个自然日内低于报告标准的交易 {len(small)} 笔，合计 {money(amount)} 元", [t.id for t in small]
        )


@register
class RW006(BaseRiskRule):
    """交易金额与身份不符：当日交易额 ≥ 申报年收入 × 3 且 ≥ 10 万。年收入未知时不判断。"""

    rule_id = "RW-006"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        income = ctx.customer.annual_income
        if income is None:
            return None
        today = ctx.in_days(1)
        amount = total(today)
        multiple = self.spec.dec("income_multiple")
        if amount < income * multiple or amount < self.spec.dec("daily_min"):
            return None
        basis = f"为申报年收入 {money(income)} 元的 {amount / income:.1f} 倍" if income > 0 else "申报年收入为 0"
        return self.hit(f"当日交易合计 {money(amount)} 元，{basis}", [t.id for t in today])


@register
class RW008(BaseRiskRule):
    """非正常时段：0:00–6:00 单笔 ≥ 10 万或当日该时段累计 ≥ 20 万，且之前 90 天同一时段没有交易。"""

    rule_id = "RW-008"

    def _night(self, t: TxnView) -> bool:
        return self.spec.integer("start_hour") <= t.trade_time.hour < self.spec.integer("end_hour")

    def match(self, ctx: RuleContext) -> RuleHit | None:
        if not self._night(ctx.txn):
            return None
        tonight = [t for t in ctx.in_days(1) if self._night(t)]
        night_total = total(tonight)
        if ctx.amount < self.spec.dec("single_min") and night_total < self.spec.dec("daily_min"):
            return None
        quiet_from = ctx.today - timedelta(days=self.spec.integer("quiet_days"))
        if any(self._night(t) and quiet_from <= t.day < ctx.today for t in ctx.history):
            return None
        start, end = self.spec.integer("start_hour"), self.spec.integer("end_hour")
        return self.hit(
            f"{start}:00–{end}:00 时段交易，本笔 {money(ctx.amount)} 元，当日该时段合计 {money(night_total)} 元；"
            f"之前 {self.spec.integer('quiet_days')} 天同一时段无交易",
            [t.id for t in tonight],
        )


@register
class RW009(BaseRiskRule):
    """整数减 1：30 个自然日内 ≥ 5 笔金额等于"报告标准线 − 1"。"""

    rule_id = "RW-009"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        targets = {line - 1 for line in self.config.report_lines}
        if ctx.amount not in targets:
            return None
        days = self.spec.integer("window_days")
        evasive = [t for t in ctx.in_days(days) if t.amount in targets]
        if len(evasive) < self.spec.integer("min_count"):
            return None
        amounts = "、".join(sorted({money(t.amount) for t in evasive if t.amount is not None}))
        return self.hit(
            f"{days} 个自然日内第 {len(evasive)} 笔金额为报告标准线减 1（{amounts} 元）", [t.id for t in evasive]
        )


@register
class RW015(BaseRiskRule):
    """身份信息变更后 72 小时内单笔 ≥ 10 万。"""

    rule_id = "RW-015"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        changed = ctx.customer.identity_changed_at
        hours = self.spec.integer("within_hours")
        if changed is None or not changed <= ctx.now <= changed + timedelta(hours=hours):
            return None
        if ctx.amount < self.spec.dec("min_amount"):
            return None
        return self.hit(f"身份信息变更后 {hours} 小时内单笔 {money(ctx.amount)} 元", [ctx.txn.id])


@register
class RW017(BaseRiskRule):
    """新开户大额：开户日起 30 个自然日内单笔 ≥ 20 万或累计 ≥ 50 万。"""

    rule_id = "RW-017"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        opened: date | None = ctx.customer.open_date
        days = self.spec.integer("within_days")
        if opened is None or not opened <= ctx.today <= opened + timedelta(days=days - 1):
            return None
        since = [t for t in ctx.all_txns() if t.day >= opened]
        amount = total(since)
        if ctx.amount < self.spec.dec("single_min") and amount < self.spec.dec("total_min"):
            return None
        return self.hit(
            f"开户后第 {(ctx.today - opened).days + 1} 天，本笔 {money(ctx.amount)} 元，"
            f"开户以来累计 {money(amount)} 元",
            [t.id for t in since],
        )


# ---------------------------------------------------------------------------
# 资金流向（转账）
# ---------------------------------------------------------------------------
@register
class RW003(BaseRiskRule):
    """快进快出：本笔转出时，24 小时内有转入，且转入之后的转出合计 ≥ 转入的 90% 并 ≥ 5 万。"""

    rule_id = "RW-003"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        if not ctx.txn.is_out:
            return None
        hours = self.spec.integer("window_hours")
        recent = ctx.in_hours(hours)
        ins = [t for t in recent if t.is_in]
        if not ins:
            return None
        first_in = min(t.trade_time for t in ins)
        outs = [t for t in recent if t.is_out and t.trade_time >= first_in]
        amount_in, amount_out = total(ins), total(outs)
        if amount_in <= 0:
            return None
        if amount_out < amount_in * self.spec.dec("out_ratio") or amount_out < self.spec.dec("min_out"):
            return None
        return self.hit(
            f"{hours} 小时内转入 {money(amount_in)} 元，"
            f"随后转出 {money(amount_out)} 元（{pct(amount_out / amount_in)}）",
            [t.id for t in ins + outs],
        )


@register
class RW004(BaseRiskRule):
    """分散转入集中转出：5 个自然日内 ≥ 5 个不同账户转入，转出合计 ≥ 20 万且 ≥ 80% 去往同一对手方。"""

    rule_id = "RW-004"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        if not ctx.txn.is_out:
            return None
        days = self.spec.integer("window_days")
        window = ctx.in_days(days)
        sources = {t.counterparty_account for t in window if t.is_in and t.counterparty_account}
        outs = [t for t in window if t.is_out]
        amount_out = total(outs)
        if len(sources) < self.spec.integer("min_sources") or amount_out < self.spec.dec("min_out"):
            return None
        by_target: dict[str, Decimal] = defaultdict(Decimal)
        for t in outs:
            by_target[t.counterparty_account or ""] += t.amount or Decimal(0)
        target, top = max(by_target.items(), key=lambda kv: kv[1])
        if top < amount_out * self.spec.dec("concentration"):
            return None
        evidence = [t.id for t in window if t.is_in or t.is_out]
        return self.hit(
            f"{days} 个自然日内 {len(sources)} 个不同账户转入；转出合计 {money(amount_out)} 元，"
            f"其中 {pct(top / amount_out)} 转至同一对手方（尾号 {tail(target)}）",
            evidence,
        )


@register
class RW005(BaseRiskRule):
    """集中转入分散转出：单笔转入 ≥ 10 万后 72 小时内，向 ≥ 5 个不同账户转出，每笔低于报告标准。"""

    rule_id = "RW-005"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        t = ctx.txn
        if not t.is_out or ctx.amount >= self.config.report_standard(t.fund_channel):
            return None
        hours = self.spec.integer("spread_hours")
        start = ctx.now - timedelta(hours=hours)
        inflow_min = self.spec.dec("inflow_min")
        big_ins = [
            x for x in ctx.history
            if x.is_in and x.amount is not None and x.amount >= inflow_min and start <= x.trade_time < ctx.now
        ]
        for inflow in sorted(big_ins, key=lambda x: x.trade_time, reverse=True):
            outs = [
                x for x in ctx.all_txns()
                if x.is_out and inflow.trade_time < x.trade_time <= ctx.now
                and x.amount is not None and x.amount < self.config.report_standard(x.fund_channel)
            ]
            targets = {x.counterparty_account for x in outs if x.counterparty_account}
            if len(targets) >= self.spec.integer("min_targets"):
                return self.hit(
                    f"单笔转入 {money(inflow.amount or Decimal(0))} 元后 {hours} 小时内，"
                    f"向 {len(targets)} 个不同账户转出 {len(outs)} 笔，每笔低于报告标准",
                    [inflow.id, *(x.id for x in outs)],
                )
        return None


@register
class RW010(BaseRiskRule):
    """关联对倒：与同一对手方 7 个自然日内既有转入也有转出、合计 ≥ 3 次，且 |转入 − 转出| < 总额 × 20%。"""

    rule_id = "RW-010"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        t = ctx.txn
        if t.transaction_type != TRANSFER or not t.counterparty_account:
            return None
        days = self.spec.integer("window_days")
        same = [
            x for x in ctx.in_days(days)
            if x.transaction_type == TRANSFER and x.counterparty_account == t.counterparty_account
        ]
        ins = [x for x in same if x.is_in]
        outs = [x for x in same if x.is_out]
        if not ins or not outs or len(same) < self.spec.integer("min_count"):
            return None
        amount_in, amount_out = total(ins), total(outs)
        gross = amount_in + amount_out
        if gross <= 0 or abs(amount_in - amount_out) >= gross * self.spec.dec("net_ratio"):
            return None
        return self.hit(
            f"{days} 个自然日内与同一对手方（尾号 {tail(t.counterparty_account)}）往来 {len(same)} 次，"
            f"转入 {money(amount_in)} 元、转出 {money(amount_out)} 元，"
            f"净额占总额 {pct(abs(amount_in - amount_out) / gross)}",
            [x.id for x in same],
        )


@register
class RW018(BaseRiskRule):
    """多账户归集：同证件号或同手机号的 ≥ 3 个账户 7 个自然日内转入同一目标账户，合计 ≥ 30 万。

    OQ-41：没有设备指纹数据，只按证件号和手机号关联。
    """

    rule_id = "RW-018"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        t = ctx.txn
        if not t.is_out or not t.counterparty_account:
            return None
        days = self.spec.integer("window_days")
        account = t.counterparty_account
        own = [x for x in ctx.in_days(days) if x.is_out and x.counterparty_account == account]
        linked = [x for x in ctx.in_days(days, ctx.linked_outflows) if x.is_out and x.counterparty_account == account]
        flows = own + linked
        accounts = {x.customer_id for x in flows}
        amount = total(flows)
        if len(accounts) < self.spec.integer("min_accounts") or amount < self.spec.dec("min_total"):
            return None
        return self.hit(
            f"{days} 个自然日内同证件号或同手机号的 {len(accounts)} 个账户向同一账户（尾号 {tail(account)}）"
            f"转入 {money(amount)} 元",
            [x.id for x in flows],
        )


@register
class RW019(BaseRiskRule):
    """涉赌涉诈：7 天内（OQ-41）转入每笔 < 5000、每日 < 20000 且都在 20:00–02:00，本笔转出 ≥ 5 万或为万元整数。"""

    rule_id = "RW-019"

    def _night(self, t: TxnView) -> bool:
        hour = t.trade_time.hour
        return hour >= self.spec.integer("night_start_hour") or hour < self.spec.integer("night_end_hour")

    def match(self, ctx: RuleContext) -> RuleHit | None:
        if not ctx.txn.is_out:
            return None
        days = self.spec.integer("window_days")
        ins = [t for t in ctx.in_days(days) if t.is_in]
        if not ins:
            return None
        single_max = self.spec.dec("small_single_max")
        if any(t.amount is None or t.amount >= single_max for t in ins):
            return None
        daily: dict[date, Decimal] = defaultdict(Decimal)
        for t in ins:
            daily[t.day] += t.amount or Decimal(0)
        if any(v >= self.spec.dec("small_daily_max") for v in daily.values()):
            return None
        if not all(self._night(t) for t in ins):
            return None
        unit = self.spec.dec("round_unit")
        is_round = unit > 0 and ctx.amount % unit == 0
        if ctx.amount < self.spec.dec("big_out_min") and not is_round:
            return None
        return self.hit(
            f"{days} 天内 {len(ins)} 笔小额转入（每笔低于 {money(single_max)} 元，都在夜间），"
            f"本笔转出 {money(ctx.amount)} 元",
            [*(t.id for t in ins), ctx.txn.id],
        )


# ---------------------------------------------------------------------------
# 对手方地区
# ---------------------------------------------------------------------------
@register
class RW011(BaseRiskRule):
    """高风险国家/地区：对手方在 FATF 黑灰名单或 OFAC 名单，且金额 ≥ 1 万。"""

    rule_id = "RW-011"
    _LISTS = (("fatf_black", "FATF 黑名单"), ("fatf_grey", "FATF 灰名单"), ("ofac", "OFAC 制裁名单"))

    def match(self, ctx: RuleContext) -> RuleHit | None:
        region = ctx.txn.counterparty_region
        listed = [label for key, label in self._LISTS if self.config.in_list(key, region)]
        if not listed or ctx.amount < self.spec.dec("min_amount"):
            return None
        return self.hit(f"对手方地区 {region} 在{'、'.join(listed)}，金额 {money(ctx.amount)} 元", [ctx.txn.id])


@register
class RW020(BaseRiskRule):
    """离岸公司：对手方注册地在离岸金融中心，金额 ≥ 10 万（OQ-41：客户都是个人，"非专业投资机构"恒为真）。"""

    rule_id = "RW-020"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        region = ctx.txn.counterparty_region
        if not self.config.in_list("offshore", region) or ctx.amount < self.spec.dec("min_amount"):
            return None
        return self.hit(f"对手方注册地 {region} 为离岸金融中心，金额 {money(ctx.amount)} 元", [ctx.txn.id])


# ---------------------------------------------------------------------------
# 客户身份与账户
# ---------------------------------------------------------------------------
@register
class RW007(BaseRiskRule):
    """频繁开销户：同一证件任意 30 个自然日内开户 ≥ 3 次，或有 ≥ 2 个账户开户后 30 天内销户。按账户判断，不看金额。"""

    rule_id = "RW-007"
    uses_amount = False

    def match(self, ctx: RuleContext) -> RuleHit | None:
        accounts = ctx.same_id_accounts
        window = self.spec.integer("open_window_days")
        need = self.spec.integer("open_count")
        opens = sorted(a.open_date for a in accounts if a.open_date is not None)
        burst = need > 0 and any(
            opens[i + need - 1] - opens[i] <= timedelta(days=window - 1) for i in range(len(opens) - need + 1)
        )
        within = self.spec.integer("close_within_days")
        quick = [
            a for a in accounts
            if a.open_date is not None and a.close_time is not None
            and (a.close_time.date() - a.open_date).days <= within - 1
        ]
        quick_hit = len(quick) >= self.spec.integer("close_count")
        if not burst and not quick_hit:
            return None
        reasons = []
        if burst:
            reasons.append(f"同一证件 {window} 个自然日内开户 ≥ {need} 次")
        if quick_hit:
            reasons.append(f"同一证件有 {len(quick)} 个账户开户后 {within} 天内销户")
        return self.hit("；".join(reasons), [ctx.txn.id])


@register
class RW012(BaseRiskRule):
    """频繁申赎：同一产品 30 个自然日内申购 ≥ 3、赎回 ≥ 3，先进先出配对后持有期 < 7 天的轮次 ≥ 3。

    按笔数判断，不看金额：未确认的赎回（金额为空）照常判定。
    """

    rule_id = "RW-012"
    uses_amount = False

    def match(self, ctx: RuleContext) -> RuleHit | None:
        t = ctx.txn
        if t.transaction_type not in (PURCHASE, REDEEM) or t.product_id is None:
            return None
        days = self.spec.integer("window_days")
        same = [
            x for x in ctx.in_days(days)
            if x.product_id == t.product_id and x.transaction_type in (PURCHASE, REDEEM)
        ]
        buys = [x for x in same if x.transaction_type == PURCHASE]
        redeems = [x for x in same if x.transaction_type == REDEEM]
        if len(buys) < self.spec.integer("min_purchases") or len(redeems) < self.spec.integer("min_redeems"):
            return None
        limit = timedelta(days=self.spec.integer("max_holding_days"))
        queue: deque[TxnView] = deque()
        short: list[tuple[TxnView, TxnView]] = []
        for x in same:  # in_days 已按时间排序
            if x.transaction_type == PURCHASE:
                queue.append(x)
            elif queue:
                buy = queue.popleft()
                if x.trade_time - buy.trade_time < limit:
                    short.append((buy, x))
        if len(short) < self.spec.integer("short_cycles"):
            return None
        return self.hit(
            f"同一产品 {days} 个自然日内申购 {len(buys)} 次、赎回 {len(redeems)} 次，"
            f"其中 {len(short)} 轮持有不足 {limit.days} 天",
            [x.id for pair in short for x in pair],
        )


@register
class RW013(BaseRiskRule):
    """PEP：客户为 PEP 且（单笔 ≥ 20 万，或新增境外对手方，或近 30 天交易额较前 90 天月均偏离超过 50%）。"""

    rule_id = "RW-013"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        if not ctx.customer.is_pep:
            return None
        t = ctx.txn
        reasons: list[str] = []
        evidence = [t.id]
        if ctx.amount >= self.spec.dec("single_min"):
            reasons.append(f"单笔 {money(ctx.amount)} 元")
        region = t.counterparty_region
        if t.counterparty_account and norm_region(region) and not self.config.in_list("domestic_regions", region):
            if not any(x.counterparty_account == t.counterparty_account for x in ctx.history):
                reasons.append(f"新增境外对手方（{region}，尾号 {tail(t.counterparty_account)}）")
        recent_days = self.spec.integer("recent_days")
        baseline_days = self.spec.integer("baseline_days")
        recent = ctx.in_days(recent_days)
        base_from = ctx.today - timedelta(days=recent_days + baseline_days - 1)
        base_to = ctx.today - timedelta(days=recent_days)
        baseline = [x for x in ctx.history if base_from <= x.day <= base_to]
        monthly = total(baseline) / (Decimal(baseline_days) / Decimal(30))
        if monthly > 0:
            recent_total = total(recent)
            change = abs(recent_total - monthly) / monthly
            if change > self.spec.dec("change_ratio"):
                reasons.append(
                    f"近 {recent_days} 天交易额 {money(recent_total)} 元，较前 {baseline_days} 天月均 "
                    f"{money(monthly)} 元变化 {pct(change)}"
                )
                evidence.extend(x.id for x in recent)
        if not reasons:
            return None
        return self.hit("PEP 客户：" + "；".join(reasons), evidence)


@register
class RW014(BaseRiskRule):
    """第三方代付：申购付款户名不是本人，且金额 ≥ 5 万。"""

    rule_id = "RW-014"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        t = ctx.txn
        payer = (t.payer_name or "").strip()
        if t.transaction_type != PURCHASE or not payer or payer == (ctx.customer.real_name or "").strip():
            return None
        if ctx.amount < self.spec.dec("min_amount"):
            return None
        return self.hit(f"申购付款户名与本人不一致（付款人 {mask_name(payer)}），金额 {money(ctx.amount)} 元", [t.id])


@register
class RW016(BaseRiskRule):
    """老年客户：≥ 65 岁，（单笔转出 ≥ 10 万 或 7 天转出 ≥ 20 万）且本笔超过过去 12 个月月均的 3 倍（OQ-41）。"""

    rule_id = "RW-016"

    def match(self, ctx: RuleContext) -> RuleHit | None:
        birth = ctx.customer.birth_date
        if birth is None or not ctx.txn.is_out:
            return None
        age = age_on(birth, ctx.today)
        if age < self.spec.integer("min_age"):
            return None
        week_days = self.spec.integer("week_days")
        week_out = total(t for t in ctx.in_days(week_days) if t.is_out)
        if ctx.amount < self.spec.dec("single_out_min") and week_out < self.spec.dec("week_out_min"):
            return None
        since = ctx.now - timedelta(days=self.spec.integer("avg_days"))
        monthly = total(t for t in ctx.history if since <= t.trade_time < ctx.now) / self.spec.dec("avg_months")
        if ctx.amount <= monthly * self.spec.dec("avg_multiple"):
            return None
        return self.hit(
            f"{age} 岁客户转出 {money(ctx.amount)} 元，{week_days} 天转出合计 {money(week_out)} 元，"
            f"过去 12 个月月均交易 {money(monthly)} 元",
            [ctx.txn.id],
        )
