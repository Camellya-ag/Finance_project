"""幂等（FR-505，API 1.1）：同一 Idempotency-Key 只产生 1 条流水，重复提交返回原流水号；缺少键返回 400。"""

from __future__ import annotations

import pytest

from app.core.exceptions import BadRequestError
from app.service.order import OrderService, PurchaseOp, RedeemOp, TransferOp
from tests.operation.conftest import new_key

pytestmark = pytest.mark.db


def _purchase_body(ready, amount: str = "5000"):
    return {"customer_id": ready.cid("cust1"), "product_id": ready.product.id, "amount": amount}


async def test_same_key_twice_one_row_same_transaction_no(client, headers, ready, events):
    key = new_key()
    h = await headers("advisor1", key)
    first = (await client.post("/api/operation/purchase", json=_purchase_body(ready), headers=h)).json()["data"]
    second = (await client.post("/api/operation/purchase", json=_purchase_body(ready), headers=h)).json()["data"]
    assert first["status"] == second["status"] == "accepted"
    assert second["transaction_no"] == first["transaction_no"]
    assert second["work_order_no"] == first["work_order_no"]
    assert len(await ready.txns("cust1")) == 1
    assert len(events.of("work_order_change")) == 1  # 重复提交不再发事件


async def test_same_key_transfer_and_redeem(client, headers, ready, events):
    await ready.holding("cust1", "5000")
    key = new_key()
    h = await headers("advisor1", key)
    body = {"customer_id": ready.cid("cust1"), "product_id": ready.product.id, "shares": "100"}
    a = (await client.post("/api/operation/redeem", json=body, headers=h)).json()["data"]
    b = (await client.post("/api/operation/redeem", json=body, headers=h)).json()["data"]
    assert a["transaction_no"] == b["transaction_no"]
    h = (await ready.get_holding("cust1"))
    assert str(h.frozen_shares) == "100.0000"  # 只冻结一次

    key = new_key()
    hm = await headers("manager1", key)
    tbody = {
        "customer_id": ready.cid("cust1"),
        "amount": "100",
        "counterparty_account": "6222000011113333",
        "counterparty_name": "赵六",
    }
    c = (await client.post("/api/operation/transfer", json=tbody, headers=hm)).json()["data"]
    d = (await client.post("/api/operation/transfer", json=tbody, headers=hm)).json()["data"]
    assert c["transaction_no"] == d["transaction_no"]
    assert len(await ready.txns("cust1")) == 2


@pytest.mark.parametrize("path", ["/api/operation/purchase", "/api/operation/redeem", "/api/operation/transfer"])
async def test_missing_idempotency_key_400(client, headers, ready, events, path):
    who = "manager1" if path.endswith("transfer") else "advisor1"
    body = {
        "customer_id": ready.cid("cust1"),
        "product_id": ready.product.id,
        "amount": "100",
        "shares": "1",
        "counterparty_account": "6222000011113333",
        "counterparty_name": "赵六",
    }
    resp = await client.post(path, json=body, headers=await headers(who))
    assert resp.status_code == 400
    fields = [e["field"] for e in resp.json()["data"]["errors"]]
    assert "Idempotency-Key" in fields
    assert await ready.txns("cust1") == []


async def test_idempotency_key_format_checked(client, headers, ready, events):
    for bad in ("", "a" * 65, "cf:abc", "key!"):
        h = await headers("advisor1")
        h["Idempotency-Key"] = bad
        resp = await client.post("/api/operation/purchase", json=_purchase_body(ready), headers=h)
        assert resp.status_code == 400, bad


async def test_concurrent_key_collision_returns_original(ready, db_session, events, monkeypatch):
    """模拟并发撞键：查重时还没看到对方的行，插入撞上唯一索引，再按键锁定读取查回原流水。"""
    svc = OrderService(db_session)
    advisor = ready.p("advisor1")
    key = new_key()
    op = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="5000")
    first = await svc.submit(advisor, op, idempotency_key=key)

    real = OrderService._find_by_key

    async def _miss_unless_locked(self, k, *, lock=False):
        return await real(self, k, lock=lock) if lock else None

    monkeypatch.setattr(OrderService, "_find_by_key", _miss_unless_locked)
    second = await svc.submit(advisor, op, idempotency_key=key)
    assert second.transaction_no == first.transaction_no
    assert len(await ready.txns("cust1")) == 1


async def test_same_key_for_different_operation_rejected(ready, db_session, events):
    svc = OrderService(db_session)
    key = new_key()
    await svc.submit(
        ready.p("advisor1"),
        PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="5000"),
        idempotency_key=key,
    )
    await ready.holding("cust1", "100")
    with pytest.raises(BadRequestError):
        await svc.submit(
            ready.p("advisor1"),
            RedeemOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, shares="1"),
            idempotency_key=key,
        )
    with pytest.raises(BadRequestError):  # 另一位经办人拿同一个键
        await svc.submit(
            ready.p("manager1"),
            TransferOp(
                customer_id=ready.cid("cust1"),
                amount="10",
                counterparty_account="6222000011113333",
                counterparty_name="赵六",
            ),
            idempotency_key=key,
        )
    assert len(await ready.txns("cust1")) == 1


async def test_service_requires_idempotency_key(ready, db_session, events):
    svc = OrderService(db_session)
    op = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="5000")
    with pytest.raises(BadRequestError):
        await svc.submit(ready.p("advisor1"), op, idempotency_key="")


async def test_service_rejects_float_amount(ready, db_session, events):
    svc = OrderService(db_session)
    op = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount=5000.5)  # type: ignore[arg-type]
    with pytest.raises(BadRequestError):
        await svc.submit(ready.p("advisor1"), op, idempotency_key=new_key())
