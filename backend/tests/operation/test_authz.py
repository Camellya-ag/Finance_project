"""授权与业务校验（FR-503、OQ-06，API 第三节）：角色、名下、适当性、起投金额、可赎回份额。"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.exceptions import BadRequestError, ForbiddenError
from app.model.entities import BizWorkOrder, FinCustomerProfile, SysUser
from app.service.order import OrderService, PurchaseOp, RedeemOp
from tests.operation.conftest import new_key

pytestmark = pytest.mark.db


def _purchase(ready, customer="cust1", product=None, amount="5000"):
    return {"customer_id": ready.cid(customer), "product_id": (product or ready.product).id, "amount": amount}


def _transfer(ready, customer="cust1", amount="100"):
    return {
        "customer_id": ready.cid(customer),
        "amount": amount,
        "counterparty_account": "6222000011114444",
        "counterparty_name": "钱七",
    }


@pytest.mark.parametrize("who", ["manager1", "risk", "admin", "cust1"])
async def test_purchase_forbidden_for_non_advisor(client, headers, ready, events, who):
    resp = await client.post("/api/operation/purchase", json=_purchase(ready), headers=await headers(who, new_key()))
    assert resp.status_code == 403, who
    assert await ready.txns("cust1") == []


@pytest.mark.parametrize("who", ["manager1", "risk", "admin"])
async def test_redeem_forbidden_for_non_advisor(client, headers, ready, events, who):
    await ready.holding("cust1", "100")
    body = {"customer_id": ready.cid("cust1"), "product_id": ready.product.id, "shares": "1"}
    resp = await client.post("/api/operation/redeem", json=body, headers=await headers(who, new_key()))
    assert resp.status_code == 403, who


@pytest.mark.parametrize("who", ["advisor1", "risk", "admin"])
async def test_transfer_forbidden_for_non_manager(client, headers, ready, events, who):
    resp = await client.post("/api/operation/transfer", json=_transfer(ready), headers=await headers(who, new_key()))
    assert resp.status_code == 403, who


async def test_not_own_customer_403(client, headers, ready, events):
    resp = await client.post(
        "/api/operation/purchase", json=_purchase(ready, "cust2"), headers=await headers("advisor1", new_key())
    )
    assert resp.status_code == 403
    resp = await client.post(
        "/api/operation/transfer", json=_transfer(ready, "cust2"), headers=await headers("manager1", new_key())
    )
    assert resp.status_code == 403
    resp = await client.put(
        "/api/operation/contact",
        json={"customer_id": ready.cid("cust2"), "phone": "13900001111"},
        headers=await headers("manager1"),
    )
    assert resp.status_code == 403


async def test_body_user_id_mismatch_403(client, headers, ready, events):
    body = {**_purchase(ready), "user_id": ready.cid("advisor2")}
    resp = await client.post("/api/operation/purchase", json=body, headers=await headers("advisor1", new_key()))
    assert resp.status_code == 403


async def test_suitability_mismatch_1005(client, headers, ready, events):
    resp = await client.post(
        "/api/operation/purchase",
        json=_purchase(ready, product=ready.risky, amount="5000"),
        headers=await headers("advisor1", new_key()),
    )
    data = resp.json()
    assert resp.status_code == 200 and data["code"] == 1005
    assert data["data"]["reason_code"] == "LEVEL_EXCEEDED"
    # 超过确认阈值时同样先判适当性，不发令牌
    resp = await client.post(
        "/api/operation/purchase",
        json=_purchase(ready, product=ready.risky, amount="50000"),
        headers=await headers("advisor1", new_key()),
    )
    assert resp.json()["code"] == 1005


async def test_below_min_amount_400(client, headers, ready, events):
    resp = await client.post(
        "/api/operation/purchase", json=_purchase(ready, amount="999.99"), headers=await headers("advisor1", new_key())
    )
    assert resp.status_code == 400 and "起投金额" in resp.json()["message"]
    resp = await client.post(
        "/api/operation/purchase", json=_purchase(ready, amount="1000"), headers=await headers("advisor1", new_key())
    )
    assert resp.json()["data"]["status"] == "accepted"


async def test_unknown_product_404(client, headers, ready, events):
    body = {"customer_id": ready.cid("cust1"), "product_id": 2**62, "amount": "5000"}
    resp = await client.post("/api/operation/purchase", json=body, headers=await headers("advisor1", new_key()))
    assert resp.status_code == 404


async def test_redeem_insufficient_shares_400(client, headers, ready, events):
    body = {"customer_id": ready.cid("cust1"), "product_id": ready.product.id, "shares": "1"}
    resp = await client.post("/api/operation/redeem", json=body, headers=await headers("advisor1", new_key()))
    assert resp.status_code == 400 and "可赎回份额不足" in resp.json()["message"]  # 没有持仓

    await ready.holding("cust1", "1000", frozen="600")
    body["shares"] = "400.0001"
    resp = await client.post("/api/operation/redeem", json=body, headers=await headers("advisor1", new_key()))
    assert resp.status_code == 400  # 冻结份额已占用 600，可赎回只有 400
    body["shares"] = "400"
    resp = await client.post("/api/operation/redeem", json=body, headers=await headers("advisor1", new_key()))
    assert resp.json()["data"]["status"] == "accepted"
    h = await ready.get_holding("cust1")
    assert h.frozen_shares == Decimal("1000.0000") and h.shares == Decimal("1000.0000")
    resp = await client.post("/api/operation/redeem", json=body, headers=await headers("advisor1", new_key()))
    assert resp.status_code == 400  # 已全部冻结


async def test_redeem_freeze_is_conditional_at_accept(ready, db_session, events):
    """提交时份额够、受理时已被别的赎回占用：条件更新影响 0 行，返回 400，流水不落库。"""
    await ready.holding("cust1", "20000")
    svc = OrderService(db_session)
    advisor = ready.p("advisor1")
    big = await svc.submit(
        advisor,
        RedeemOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, shares="15000"),
        idempotency_key=new_key(),
    )
    assert big.status == "pending_confirm"
    await svc.submit(
        advisor,
        RedeemOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, shares="10000"),
        idempotency_key=new_key(),
    )
    with pytest.raises(BadRequestError, match="可赎回份额不足"):
        await svc.confirm(advisor, big.pending_confirm.confirm_token)
    txns = await ready.txns("cust1")
    assert len(txns) == 1 and txns[0].shares == Decimal("10000.0000")
    assert (await ready.get_holding("cust1")).frozen_shares == Decimal("10000.0000")


async def test_service_checks_agent_capability(ready, db_session, events):
    """经对话进入时还要过 Agent 能力上限：未登记的 Agent 一律拒绝。"""
    svc = OrderService(db_session, via_agent="no_such_agent")
    op = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="5000")
    with pytest.raises(ForbiddenError):
        await svc.submit(ready.p("advisor1"), op, idempotency_key=new_key())


# ---------------------------------------------------------------- 联系信息
async def test_contact_update_masks_and_closes_work_order(client, headers, ready, db_session, events):
    resp = await client.put(
        "/api/operation/contact",
        json={"customer_id": ready.cid("cust1"), "phone": "13900001111", "email": "zhang@example.com"},
        headers=await headers("manager1"),
    )
    data = resp.json()
    assert data["code"] == 200, data
    d = data["data"]
    assert d["phone"] == "139****1111" and d["email"] == "z***@example.com"
    assert d["updated_fields"] == ["email", "phone"]
    user = await db_session.get(SysUser, ready.cid("cust1"), populate_existing=True)
    assert user.phone == "13900001111"
    prof = (
        await db_session.scalars(
            select(FinCustomerProfile)
            .where(FinCustomerProfile.customer_id == ready.cid("cust1"))
            .execution_options(populate_existing=True)
        )
    ).one()
    assert prof.identity_changed_at is not None
    wo = (await db_session.scalars(select(BizWorkOrder).where(BizWorkOrder.work_order_no == d["work_order_no"]))).one()
    assert wo.order_type == "信息变更" and wo.status == "已完成" and wo.current_node == "完成"
    assert wo.submitter_id == ready.cid("manager1") and wo.reviewer_id == ready.system_user_id
    assert "13900001111" not in str(wo.biz_content)  # 工单里不放明文
    assert [e["action"] for e in wo.flow_log] == ["create", "assign", "submit", "approve"]
    assert [p.new_status for p in events.of("work_order_change")] == ["待处理", "处理中", "待审核", "已完成"]


async def test_contact_update_requires_one_field(client, headers, ready, events):
    resp = await client.put(
        "/api/operation/contact", json={"customer_id": ready.cid("cust1")}, headers=await headers("manager1")
    )
    assert resp.status_code == 400
    resp = await client.put(
        "/api/operation/contact",
        json={"customer_id": ready.cid("cust1"), "phone": "12345"},
        headers=await headers("manager1"),
    )
    assert resp.status_code == 400


async def test_contact_update_forbidden_for_advisor(client, headers, ready, events):
    resp = await client.put(
        "/api/operation/contact",
        json={"customer_id": ready.cid("cust1"), "address": "北京市朝阳区某街道 1 号"},
        headers=await headers("advisor1"),
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------- 交易进度
async def test_transaction_progress_scopes(client, headers, ready, events):
    resp = await client.post(
        "/api/operation/purchase", json=_purchase(ready), headers=await headers("advisor1", new_key())
    )
    no = resp.json()["data"]["transaction_no"]
    url = f"/api/operation/transaction/{no}"
    for who in ("cust1", "advisor1", "manager1", "risk", "admin"):
        r = await client.get(url, headers=await headers(who))
        assert r.status_code == 200, who
    d = r.json()["data"]
    assert d["transaction_no"] == no and d["transaction_type"] == "申购" and d["status"] == "待确认"
    assert d["amount"] == "5000.00" and d["shares"] is None
    assert d["product"]["product_id"] == ready.product.id
    assert d["trade_time"].endswith("+08:00")
    for who in ("cust2", "advisor2", "manager2"):
        r = await client.get(url, headers=await headers(who))
        assert r.status_code == 403, who
    r = await client.get("/api/operation/transaction/T-NOT-EXIST", headers=await headers("risk"))
    assert r.status_code == 404
