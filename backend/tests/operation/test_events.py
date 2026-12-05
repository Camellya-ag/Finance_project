"""事件发布（FR-505，API 第六节）：large_transaction 只在金额 > 5 万的申购、转账提交后发 1 次，事务回滚不发。"""

from __future__ import annotations

import pytest

from app.service import workorder_trace
from app.service.order import OrderService, PurchaseOp, TransferOp
from tests.operation.conftest import new_key

pytestmark = pytest.mark.db


def _transfer(ready, amount: str) -> TransferOp:
    return TransferOp(
        customer_id=ready.cid("cust1"),
        amount=amount,
        counterparty_account="6222000011116666",
        counterparty_name="周九",
        counterparty_region="中国香港",
    )


async def _purchase_confirmed(svc, ready, amount: str):
    pending = await svc.submit(
        ready.p("advisor1"),
        PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount=amount),
        idempotency_key=new_key(),
    )
    assert pending.status == "pending_confirm"
    return await svc.confirm(ready.p("advisor1"), pending.pending_confirm.confirm_token)


async def test_large_purchase_50000_01_publishes_once(ready, db_session, events):
    svc = OrderService(db_session)
    pending = await svc.submit(
        ready.p("advisor1"),
        PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="50000.01"),
        idempotency_key=new_key(),
    )
    assert events.of("large_transaction") == []  # 待确认时还没受理
    accepted = await svc.confirm(ready.p("advisor1"), pending.pending_confirm.confirm_token)
    large = events.of("large_transaction")
    assert len(large) == 1
    p = large[0]
    assert p.transaction_no == accepted.transaction_no and p.amount == "50000.01"
    assert p.transaction_type == "申购" and p.operator_id == ready.cid("advisor1")
    assert p.customer_id == ready.cid("cust1")
    assert [src for et, src, _ in events.items if et == "large_transaction"] == ["operator"]


async def test_purchase_50000_does_not_publish(ready, db_session, events):
    await _purchase_confirmed(OrderService(db_session), ready, "50000")
    assert events.of("large_transaction") == []
    assert len(events.of("work_order_change")) == 1  # 只有新建工单


async def test_large_transfer_50000_01_publishes_once(ready, db_session, events):
    svc = OrderService(db_session)
    pending = await svc.submit(ready.p("manager1"), _transfer(ready, "50000.01"), idempotency_key=new_key())
    accepted = await svc.confirm(ready.p("manager1"), pending.pending_confirm.confirm_token)
    large = events.of("large_transaction")
    assert len(large) == 1 and large[0].transaction_no == accepted.transaction_no
    assert large[0].transaction_type == "转账"
    # 转账受理即关闭工单：新建 + 三步
    assert [c.new_status for c in events.of("work_order_change")] == ["待处理", "处理中", "待审核", "已完成"]


async def test_transfer_50000_does_not_publish(ready, db_session, events):
    svc = OrderService(db_session)
    res = await svc.submit(ready.p("manager1"), _transfer(ready, "50000"), idempotency_key=new_key())
    assert res.status == "accepted"
    assert events.of("large_transaction") == []


async def test_large_redeem_never_publishes(ready, db_session, events):
    from app.service.order import RedeemOp

    await ready.holding("cust1", "100000")
    svc = OrderService(db_session)
    pending = await svc.submit(
        ready.p("advisor1"),
        RedeemOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, shares="60000"),
        idempotency_key=new_key(),
    )
    await svc.confirm(ready.p("advisor1"), pending.pending_confirm.confirm_token)
    assert events.of("large_transaction") == []


async def _boom(*args, **kwargs):
    raise RuntimeError("工单写入失败")


async def test_rollback_after_confirm_publishes_nothing(ready, db_session, events, monkeypatch):
    """受理事务里写工单失败：流水随保存点回滚，large_transaction 和工单事件都不发。"""
    svc = OrderService(db_session)
    pending = await svc.submit(ready.p("manager1"), _transfer(ready, "60000.00"), idempotency_key=new_key())
    assert pending.status == "pending_confirm"
    monkeypatch.setattr(workorder_trace, "create_trace_order", _boom)
    with pytest.raises(RuntimeError):
        await svc.confirm(ready.p("manager1"), pending.pending_confirm.confirm_token)
    assert await ready.txns("cust1") == []
    assert events.items == []


async def test_rollback_direct_accept_publishes_nothing(ready, db_session, events, monkeypatch):
    monkeypatch.setattr(workorder_trace, "create_trace_order", _boom)
    svc = OrderService(db_session)
    with pytest.raises(RuntimeError):
        await svc.submit(ready.p("manager1"), _transfer(ready, "100"), idempotency_key=new_key())
    with pytest.raises(RuntimeError):
        await svc.submit(
            ready.p("advisor1"),
            PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="5000"),
            idempotency_key=new_key(),
        )
    assert await ready.txns("cust1") == []
    assert events.items == []
