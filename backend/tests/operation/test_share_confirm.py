"""份额确认任务（表设计 3.4、3.5）：申购加持仓、赎回扣减并解冻、工单三步关闭、重复执行不重复确认。"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.model.entities import BizWorkOrder, FinTransaction
from app.service.order import OrderService, PurchaseOp, RedeemOp, confirm_date_for, now_bj
from app.service.share_confirm import confirm_one, run_share_confirm
from tests.operation.conftest import new_key

pytestmark = pytest.mark.db

LATER = timedelta(seconds=120)  # 比 demo_confirm_delay_seconds（60）晚


async def _wo(db, txn_id: int) -> BizWorkOrder:
    return (
        await db.scalars(
            select(BizWorkOrder)
            .where(BizWorkOrder.transaction_id == txn_id)
            .execution_options(populate_existing=True)
        )
    ).one()


async def _txn(db, no: str) -> FinTransaction:
    return (
        await db.scalars(
            select(FinTransaction)
            .where(FinTransaction.transaction_no == no)
            .execution_options(populate_existing=True)
        )
    ).one()


async def test_purchase_confirm_adds_holding_and_closes_work_order(ready, db_session, events):
    svc = OrderService(db_session)
    res = await svc.submit(
        ready.p("advisor1"),
        PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="10000"),
        idempotency_key=new_key(),
    )
    txn = await _txn(db_session, res.transaction_no)
    wo = await _wo(db_session, txn.id)
    assert wo.order_type == "产品申购" and wo.status == "待处理" and wo.submitter_id == ready.cid("advisor1")
    assert await ready.get_holding("cust1") is None
    events.items.clear()

    # 未满延迟秒数：不确认
    assert await run_share_confirm(db_session, now=txn.trade_time + timedelta(seconds=10)) == 0
    assert (await _txn(db_session, res.transaction_no)).status == "待确认"

    assert await run_share_confirm(db_session, now=txn.trade_time + LATER) == 1
    txn = await _txn(db_session, res.transaction_no)
    assert txn.status == "已确认" and txn.nav == Decimal("1.250000")
    assert txn.fee == Decimal("150.00")  # 10000 × 1.5%
    assert txn.shares == Decimal("7880.0000")  # (10000 − 150) ÷ 1.25
    assert txn.confirm_time is not None
    h = await ready.get_holding("cust1")
    assert h.shares == Decimal("7880.0000") and h.cost_amount == Decimal("10000.00")
    assert h.current_value == Decimal("9850.00") and h.status == "持有中"
    wo = await _wo(db_session, txn.id)
    assert wo.status == "已完成" and wo.current_node == "完成"
    assert wo.handler_id == ready.system_user_id and wo.reviewer_id == ready.system_user_id
    assert [e["action"] for e in wo.flow_log] == ["create", "assign", "submit", "approve"]
    assert all(e["by"] == ready.system_user_id for e in wo.flow_log[1:])
    changes = events.of("work_order_change")
    assert [(c.old_status, c.new_status, c.flow_seq) for c in changes] == [
        ("待处理", "处理中", 2),
        ("处理中", "待审核", 3),
        ("待审核", "已完成", 4),
    ]

    # 重复执行：不再确认，持仓不变，不再发事件
    events.items.clear()
    assert await run_share_confirm(db_session, now=txn.trade_time + LATER) == 0
    assert await confirm_one(db_session, txn.id) is False
    assert (await ready.get_holding("cust1")).shares == Decimal("7880.0000")
    assert events.items == []


async def test_purchase_adds_to_existing_holding(ready, db_session, events):
    await ready.holding("cust1", "1000")  # 成本 1250
    svc = OrderService(db_session)
    res = await svc.submit(
        ready.p("advisor1"),
        PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="5000"),
        idempotency_key=new_key(),
    )
    txn = await _txn(db_session, res.transaction_no)
    await run_share_confirm(db_session, now=txn.trade_time + LATER)
    h = await ready.get_holding("cust1")
    assert h.shares == Decimal("1000") + Decimal("3940.0000")  # (5000 − 75) ÷ 1.25
    assert h.cost_amount == Decimal("6250.00")


async def test_redeem_freezes_then_deducts_and_unfreezes(ready, db_session, events):
    await ready.holding("cust1", "10000")
    svc = OrderService(db_session)
    res = await svc.submit(
        ready.p("advisor1"),
        RedeemOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, shares="4000"),
        idempotency_key=new_key(),
    )
    txn = await _txn(db_session, res.transaction_no)
    assert txn.amount is None and txn.shares == Decimal("4000.0000")  # 受理时金额为空
    h = await ready.get_holding("cust1")
    assert h.shares == Decimal("10000.0000") and h.frozen_shares == Decimal("4000.0000")

    assert await run_share_confirm(db_session, now=txn.trade_time + LATER) == 1
    txn = await _txn(db_session, res.transaction_no)
    assert txn.status == "已确认"
    assert txn.fee == Decimal("25.00")  # 4000 × 1.25 × 0.5%
    assert txn.amount == Decimal("4975.00")
    h = await ready.get_holding("cust1")
    assert h.shares == Decimal("6000.0000") and h.frozen_shares == Decimal("0.0000")
    assert h.cost_amount == Decimal("7500.00")  # 成本 12500 按份额比例保留 60%
    assert (await _wo(db_session, txn.id)).status == "已完成"

    assert await run_share_confirm(db_session, now=txn.trade_time + LATER) == 0
    assert (await ready.get_holding("cust1")).shares == Decimal("6000.0000")


async def test_redeem_all_clears_holding(ready, db_session, events):
    await ready.holding("cust1", "500")
    svc = OrderService(db_session)
    res = await svc.submit(
        ready.p("advisor1"),
        RedeemOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, shares="500"),
        idempotency_key=new_key(),
    )
    txn = await _txn(db_session, res.transaction_no)
    await run_share_confirm(db_session, now=txn.trade_time + LATER)
    h = await ready.get_holding("cust1")
    assert h.shares == 0 and h.frozen_shares == 0 and h.status == "已清仓" and h.cost_amount == 0


async def test_transfer_not_touched_by_share_confirm(ready, db_session, events):
    from app.service.order import TransferOp

    svc = OrderService(db_session)
    res = await svc.submit(
        ready.p("manager1"),
        TransferOp(
            customer_id=ready.cid("cust1"),
            amount="100",
            counterparty_account="6222000011115555",
            counterparty_name="孙八",
        ),
        idempotency_key=new_key(),
    )
    txn = await _txn(db_session, res.transaction_no)
    assert txn.status == "已确认" and txn.direction == "转出" and txn.confirm_date is None
    assert txn.confirm_time is not None
    assert (await _wo(db_session, txn.id)).status == "已完成"  # 受理即关闭
    assert await run_share_confirm(db_session, now=now_bj() + LATER) == 0


@pytest.mark.parametrize(
    ("trade", "expected"),
    [
        ("2026-12-04 14:59:59", "2026-12-07"),  # 周五 15:00 前 → 下周一
        ("2026-12-04 15:00:00", "2026-12-08"),  # 周五 15:00 → 下周二
        ("2026-12-07 10:00:00", "2026-12-08"),  # 周一上午 → 周二
        ("2026-12-05 10:00:00", "2026-12-07"),  # 周六 → 周一
    ],
)
def test_confirm_date_cutoff(trade, expected):
    assert confirm_date_for(datetime.fromisoformat(trade)).isoformat() == expected
