"""二次确认阈值（FR-504 验收）：等于阈值不需确认，刚超过就需要。走 REST 接口。"""

from __future__ import annotations

import pytest

from tests.operation.conftest import new_key

pytestmark = pytest.mark.db


async def _purchase(client, headers, ready, amount: str, key: str | None = None):
    h = await headers("advisor1", key or new_key())
    body = {"customer_id": ready.cid("cust1"), "product_id": ready.product.id, "amount": amount}
    return await client.post("/api/operation/purchase", json=body, headers=h)


async def _transfer(client, headers, ready, amount: str):
    h = await headers("manager1", new_key())
    body = {
        "customer_id": ready.cid("cust1"),
        "amount": amount,
        "counterparty_account": "6222000011112222",
        "counterparty_name": "王五",
        "counterparty_region": "中国大陆",
    }
    return await client.post("/api/operation/transfer", json=body, headers=h)


async def _redeem(client, headers, ready, shares: str):
    h = await headers("advisor1", new_key())
    body = {"customer_id": ready.cid("cust1"), "product_id": ready.product.id, "shares": shares}
    return await client.post("/api/operation/redeem", json=body, headers=h)


async def test_purchase_10000_accepted_directly(client, headers, ready, events):
    resp = await _purchase(client, headers, ready, "10000")
    data = resp.json()
    assert resp.status_code == 200 and data["code"] == 200, data
    assert data["data"]["status"] == "accepted"
    assert data["data"]["transaction_status"] == "待确认"
    assert data["data"]["transaction_no"].startswith("T")
    assert data["data"]["work_order_no"].startswith("WO")
    assert data["data"]["confirm_date"]
    assert len(await ready.txns("cust1")) == 1


async def test_purchase_10000_01_needs_confirm(client, headers, ready, events):
    resp = await _purchase(client, headers, ready, "10000.01")
    data = resp.json()["data"]
    assert data["status"] == "pending_confirm"
    pc = data["pending_confirm"]
    assert pc["confirm_token"] and pc["expires_at"].endswith("+08:00")
    assert "10,000.01 元" in pc["summary"] and "张*" in pc["summary"]
    assert await ready.txns("cust1") == []  # 确认之前没有流水


async def test_purchase_accepts_number_and_rejects_three_decimals(client, headers, ready, events):
    h = await headers("advisor1", new_key())
    body = {"customer_id": ready.cid("cust1"), "product_id": ready.product.id, "amount": 5000.5}
    assert (await client.post("/api/operation/purchase", json=body, headers=h)).json()["data"]["status"] == "accepted"
    resp = await _purchase(client, headers, ready, "5000.001")
    assert resp.status_code == 400


async def test_transfer_50000_accepted_directly(client, headers, ready, events):
    resp = await _transfer(client, headers, ready, "50000")
    data = resp.json()["data"]
    assert data["status"] == "accepted"
    assert data["transaction_status"] == "已确认"  # 转账没有份额确认
    assert data["confirm_date"] is None


async def test_transfer_50000_01_needs_confirm(client, headers, ready, events):
    resp = await _transfer(client, headers, ready, "50000.01")
    assert resp.json()["data"]["status"] == "pending_confirm"
    assert await ready.txns("cust1") == []


async def test_redeem_10000_shares_accepted_directly(client, headers, ready, events):
    await ready.holding("cust1", "30000")
    resp = await _redeem(client, headers, ready, "10000")
    data = resp.json()["data"]
    assert data["status"] == "accepted" and data["transaction_status"] == "待确认"


async def test_redeem_10000_0001_shares_needs_confirm(client, headers, ready, events):
    await ready.holding("cust1", "30000")
    resp = await _redeem(client, headers, ready, "10000.0001")
    assert resp.json()["data"]["status"] == "pending_confirm"
    assert await ready.txns("cust1") == []
