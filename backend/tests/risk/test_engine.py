"""RiskEngine.monitor（FR-603、FR-604，架构 4.5，表设计 3.4、3.7、3.8）与下单接入。

- 重复监测同一流水只产生一次预警；命中后工单关联 alert_id；回滚时不发事件；
- 赎回受理时金额为空，按金额判断的规则跳过；30 天同类历史（OQ-27）走库内 JSON_OVERLAPS 查询；
- 关联账户（同证件号、同手机号）的上下文组装；启动补偿；50,000.01 元申购受理后被监测。
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.model.entities import BizWorkOrder, FinRiskAlert, FinTransaction, SysUser
from app.rules import evaluate_rules
from app.service.order import OrderService, PurchaseOp
from app.service.risk_engine import PENDING_KEY, RiskEngine, compensate_unmonitored, now_bj
from tests.conftest import _TEST_HASH
from tests.operation.conftest import new_key

pytestmark = pytest.mark.db


async def _reload(db, txn_id: int) -> FinTransaction:
    return (
        await db.scalars(
            select(FinTransaction).where(FinTransaction.id == txn_id).execution_options(populate_existing=True)
        )
    ).one()


async def _count(db, model, **where) -> int:
    stmt = select(func.count()).select_from(model)
    for k, v in where.items():
        stmt = stmt.where(getattr(model, k) == v)
    return int(await db.scalar(stmt))


async def test_repeat_monitor_creates_one_alert(db_session, ready, add_txn, events, pending_clean):
    txn = await add_txn(amount="10000", counterparty_region="伊朗")  # RW-011
    engine = RiskEngine(db_session)
    first = await engine.monitor(txn.id)
    second = await engine.monitor(txn.id)

    assert first.already_monitored is False and second.already_monitored is True
    assert [h.rule_id for h in first.hits] == ["RW-011"]
    assert second.model_dump(exclude={"already_monitored"}) == first.model_dump(exclude={"already_monitored"})
    cid = ready.cid("cust1")
    assert await _count(db_session, FinRiskAlert, customer_id=cid) == 1
    assert await _count(db_session, BizWorkOrder, customer_id=cid, order_type="可疑交易上报") == 1
    assert len(events.of("risk_alert")) == 1


async def test_hit_writes_alert_and_linked_work_order(db_session, ready, add_txn, events, pending_clean):
    txn = await add_txn(amount="10000", counterparty_region="伊朗")
    result = await RiskEngine(db_session).monitor(txn.id)

    assert result.alert is not None and result.alert.alert_level == "red" and result.alert.confidence == 0.85
    alert = await db_session.get(FinRiskAlert, result.alert.alert_id)
    assert (alert.alert_level, alert.confidence, alert.alert_source) == ("高", Decimal("0.85"), "规则命中")
    assert alert.trigger_rules == ["RW-011"] and alert.transaction_ids[0] == txn.id
    assert alert.rule_version and alert.alert_type == "疑似洗钱"

    order = (await db_session.scalars(select(BizWorkOrder).where(BizWorkOrder.alert_id == alert.id))).one()
    assert order.order_type == "可疑交易上报" and order.transaction_id == txn.id
    assert order.submitter_id == ready.system_user_id and order.status == "待处理" and order.priority == "特急"
    assert order.work_order_no == result.alert.work_order_no
    assert order.flow_log[0]["action"] == "create" and order.flow_log[0]["from"] is None

    assert (await _reload(db_session, txn.id)).monitored_at is not None
    assert await pending_clean.sismember(PENDING_KEY, str(alert.id))
    [payload] = events.of("risk_alert")
    assert (payload.alert_id, payload.alert_level, payload.rule_ids) == (alert.id, "red", ["RW-011"])
    assert [src for et, src, _ in events.items if et == "risk_alert"] == ["risk"]
    assert [c.order_id for c in events.of("work_order_change")] == [order.id]


async def test_rollback_publishes_nothing(db_session, ready, add_txn, events, pending_clean, monkeypatch):
    txn = await add_txn(amount="10000", counterparty_region="伊朗")

    async def boom(*args, **kwargs):
        raise RuntimeError("工单写入失败")

    monkeypatch.setattr(RiskEngine, "_create_report_order", boom)
    with pytest.raises(RuntimeError):
        await RiskEngine(db_session).monitor(txn.id)

    assert (await _reload(db_session, txn.id)).monitored_at is None  # 补偿扫描还能再跑
    assert await _count(db_session, FinRiskAlert, customer_id=ready.cid("cust1")) == 0
    assert events.items == []
    assert await pending_clean.scard(PENDING_KEY) == 0


async def test_redeem_without_amount_skips_amount_rules(db_session, ready, add_txn, events, pending_clean):
    """赎回受理时金额为空：按金额判断的 17 条跳过；RW-012 按笔数照常判定并命中。"""
    now = now_bj()
    for kind, ago in (("申购", timedelta(days=20)), ("赎回", timedelta(days=14)), ("申购", timedelta(days=12)),
                      ("赎回", timedelta(days=6)), ("申购", timedelta(days=6, hours=23))):
        await add_txn(kind=kind, amount="1000", at=now - ago)
    redeem = await add_txn(kind="赎回", amount=None, shares=Decimal("100"), at=now)

    engine = RiskEngine(db_session)
    evaluation = evaluate_rules(await engine.build_context(redeem), engine.rules)
    assert set(evaluation.skipped) == {f"RW-{i:03d}" for i in range(1, 21)} - {"RW-002", "RW-007", "RW-012"}

    result = await engine.monitor(redeem.id)
    assert [h.rule_id for h in result.hits] == ["RW-012"]
    assert result.alert is not None and result.alert.alert_level == "blue"


async def test_history_within_30_days_raises_level(db_session, ready, add_txn, events, pending_clean):
    """OQ-27：30 天内同一客户命中过 RW-001，本次单条命中 RW-001（中风险）→ 黄。"""
    prior = FinRiskAlert(
        alert_no="ALT-TEST-PRIOR",
        customer_id=ready.cid("cust1"),
        alert_source="规则命中",
        alert_type="大额交易",
        alert_level="低",
        confidence=Decimal("0.40"),
        trigger_rules=["RW-001"],
        history_hits=[],
        transaction_ids=[],
    )
    db_session.add(prior)
    await db_session.flush()
    txn = await add_txn(kind="申购", amount="50000", fund_channel="现金")

    result = await RiskEngine(db_session).monitor(txn.id)
    assert [h.rule_id for h in result.hits] == ["RW-001"]
    assert result.alert is not None and result.alert.alert_level == "yellow" and result.alert.confidence == 0.65
    alert = await db_session.get(FinRiskAlert, result.alert.alert_id)
    assert alert.history_hits == [{"alert_id": prior.id, "rule": "RW-001"}]


async def test_linked_accounts_feed_rw018(db_session, ready, add_txn, events, pending_clean):
    """同证件号、同手机号的另外两个客户 7 天内都转给同一账户，合计 30 万 → RW-018。"""
    me = ready.world.users["cust1"]
    me.id_card = "110101199001011234"
    target = "6222999988887777"
    others = []
    for i, link in enumerate(({"id_card": me.id_card}, {"phone": me.phone})):
        u = SysUser(
            username=f"t_link{i}", password_hash=_TEST_HASH, user_type="CUSTOMER",
            customer_level="普通", real_name="关联客户", **link,
        )
        db_session.add(u)
        others.append(u)
    await db_session.flush()
    for i, u in enumerate(others):
        ready.world.users[f"link{i}"] = u
        await add_txn(f"link{i}", amount="100000", at=None, counterparty_account=target)
    txn = await add_txn(amount="100000", counterparty_account=target)

    engine = RiskEngine(db_session)
    ctx = await engine.build_context(txn)
    assert {t.customer_id for t in ctx.linked_outflows} == {u.id for u in others}
    assert {a.customer_id for a in ctx.same_id_accounts} == {me.id, others[0].id}
    result = await engine.monitor(txn.id)
    assert "RW-018" in [h.rule_id for h in result.hits]


async def test_compensation_monitors_unmonitored_business_txn(db_session, ready, add_txn, events, pending_clean):
    txn = await add_txn(amount="100")
    seed = await add_txn(amount="100", source="种子数据")
    report = await compensate_unmonitored(since=txn.trade_time, db=db_session)

    assert txn.id not in report.failed and report.monitored >= 1
    assert (await _reload(db_session, txn.id)).monitored_at is not None
    assert (await _reload(db_session, seed.id)).monitored_at is None  # 只补业务操作流水


async def test_purchase_50000_01_is_monitored_after_accept(db_session, ready, events, pending_clean):
    svc = OrderService(db_session)
    pending = await svc.submit(
        ready.p("advisor1"),
        PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="50000.01"),
        idempotency_key=new_key(),
    )
    accepted = await svc.confirm(ready.p("advisor1"), pending.pending_confirm.confirm_token)
    txn = (
        await db_session.scalars(
            select(FinTransaction)
            .where(FinTransaction.transaction_no == accepted.transaction_no)
            .execution_options(populate_existing=True)
        )
    ).one()
    assert txn.amount == Decimal("50000.01") and txn.monitored_at is not None
