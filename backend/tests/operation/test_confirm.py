"""二次确认（FR-504、OQ-29，API 2.7 确认、第五节）：确认后才产生流水；超时、换人、重复使用、同会话新操作都失效。"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.ai.memory.short_term import meta_key
from app.core.database import get_redis
from app.core.exceptions import BadRequestError, BusinessError, ForbiddenError
from app.model.entities import FinCustomerProfile
from app.service.confirm_store import SESSION_TOKEN_FIELD, ConfirmStore, confirm_key, session_meta_key
from app.service.order import OrderService, PurchaseOp
from app.service.suitability import today_bj
from tests.operation.conftest import new_key

pytestmark = pytest.mark.db

EXPIRED = "确认已失效，请重新发起"


async def _pending_purchase(client, headers, ready, amount: str = "20000") -> str:
    h = await headers("advisor1", new_key())
    body = {"customer_id": ready.cid("cust1"), "product_id": ready.product.id, "amount": amount}
    data = (await client.post("/api/operation/purchase", json=body, headers=h)).json()["data"]
    assert data["status"] == "pending_confirm", data
    return data["pending_confirm"]["confirm_token"]


async def _confirm(client, headers, who: str, token: str, **extra):
    body = {"confirm_token": token, **extra}
    return await client.post("/api/operation/confirm", json=body, headers=await headers(who))


async def test_confirm_creates_transaction_only_after_confirm(client, headers, ready, events):
    token = await _pending_purchase(client, headers, ready, "20000")
    assert await ready.txns("cust1") == []
    resp = await _confirm(client, headers, "advisor1", token)
    data = resp.json()
    assert data["code"] == 200, data
    assert data["data"]["status"] == "accepted" and data["data"]["transaction_status"] == "待确认"
    txns = await ready.txns("cust1")
    assert len(txns) == 1
    assert txns[0].amount == Decimal("20000.00")  # 用的是令牌里的参数
    assert txns[0].idempotency_key == f"cf:{token}"
    assert txns[0].transaction_no == data["data"]["transaction_no"]


async def test_confirm_after_ttl_expired_is_invalid(client, headers, ready, events):
    token = await _pending_purchase(client, headers, ready)
    r = get_redis()
    assert await r.ttl(confirm_key(token)) > 290  # TTL 300 秒
    await r.pexpire(confirm_key(token), 1)  # 让键过期，等效于超过 5 分钟
    await asyncio.sleep(0.05)
    resp = await _confirm(client, headers, "advisor1", token)
    assert resp.status_code == 400 and resp.json()["message"] == EXPIRED
    assert await ready.txns("cust1") == []


async def test_other_user_confirm_403_and_operator_still_can(client, headers, ready, events):
    token = await _pending_purchase(client, headers, ready)
    for other in ("advisor2", "manager1", "admin"):
        resp = await _confirm(client, headers, other, token)
        assert resp.status_code == 403, (other, resp.json())
    assert await ConfirmStore().exists(token)  # 令牌保留
    assert await ready.txns("cust1") == []
    resp = await _confirm(client, headers, "advisor1", token)
    assert resp.json()["data"]["status"] == "accepted"


async def test_customer_cannot_confirm_operator_token(client, headers, ready, events):
    token = await _pending_purchase(client, headers, ready)
    resp = await _confirm(client, headers, "cust1", token)
    assert resp.status_code == 403


async def test_token_used_once_then_invalid(client, headers, ready, events):
    token = await _pending_purchase(client, headers, ready)
    assert (await _confirm(client, headers, "advisor1", token)).json()["data"]["status"] == "accepted"
    resp = await _confirm(client, headers, "advisor1", token)
    assert resp.status_code == 400 and resp.json()["message"] == EXPIRED
    assert len(await ready.txns("cust1")) == 1


async def test_unknown_token_invalid(client, headers, ready, events):
    resp = await _confirm(client, headers, "advisor1", "no-such-token")
    assert resp.status_code == 400 and resp.json()["message"] == EXPIRED


async def test_confirm_rejects_business_params(client, headers, ready, events):
    token = await _pending_purchase(client, headers, ready, "20000")
    resp = await _confirm(client, headers, "advisor1", token, amount="99999")
    assert resp.status_code == 400 and resp.json()["message"] == "参数错误"
    resp = await _confirm(client, headers, "advisor1", token, customer_id=ready.cid("cust2"))
    assert resp.status_code == 400
    # 带参数的请求没有消耗令牌；正常确认仍按原参数执行
    assert (await _confirm(client, headers, "advisor1", token)).json()["data"]["status"] == "accepted"
    assert (await ready.txns("cust1"))[0].amount == Decimal("20000.00")


async def test_same_session_new_operation_invalidates_old_token(ready, db_session, events):
    svc = OrderService(db_session)
    advisor = ready.p("advisor1")
    op1 = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="20000")
    op2 = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="30000")
    first = await svc.submit(advisor, op1, idempotency_key=new_key(), session_id="sess-op-1")
    second = await svc.submit(advisor, op2, idempotency_key=new_key(), session_id="sess-op-1")
    old, new = first.pending_confirm.confirm_token, second.pending_confirm.confirm_token
    assert await ConfirmStore().latest_token("sess-op-1") == new
    with pytest.raises(BadRequestError) as exc:
        await svc.confirm(advisor, old)
    assert exc.value.message == EXPIRED
    accepted = await svc.confirm(advisor, new)
    assert accepted.status == "accepted"
    txns = await ready.txns("cust1")
    assert len(txns) == 1 and txns[0].amount == Decimal("30000.00")
    assert await ConfirmStore().latest_token("sess-op-1") is None  # 用过即清


async def test_other_session_token_not_affected(ready, db_session, events):
    svc = OrderService(db_session)
    advisor = ready.p("advisor1")
    op = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="20000")
    a = await svc.submit(advisor, op, idempotency_key=new_key(), session_id="sess-a")
    await svc.submit(advisor, op, idempotency_key=new_key(), session_id="sess-b")
    assert (await svc.confirm(advisor, a.pending_confirm.confirm_token)).status == "accepted"


async def test_session_meta_key_ttl_set_when_new(ready, db_session, events):
    svc = OrderService(db_session)
    op = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="20000")
    await svc.submit(ready.p("advisor1"), op, idempotency_key=new_key(), session_id="sess-ttl")
    r = get_redis()
    assert 0 < await r.ttl(session_meta_key("sess-ttl")) <= 300
    # 已有的会话元数据保留原 TTL
    await r.hset(session_meta_key("sess-keep"), mapping={"owner": "1"})
    await r.expire(session_meta_key("sess-keep"), 1800)
    await svc.submit(ready.p("advisor1"), op, idempotency_key=new_key(), session_id="sess-keep")
    assert await r.ttl(session_meta_key("sess-keep")) > 300
    assert await r.hget(session_meta_key("sess-keep"), SESSION_TOKEN_FIELD)


def test_session_meta_key_matches_short_term_memory():
    assert session_meta_key("abc") == meta_key("abc")


async def test_confirm_rechecks_suitability(client, headers, ready, db_session, events):
    token = await _pending_purchase(client, headers, ready)
    prof = (
        await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == ready.cid("cust1")))
    ).one()
    prof.assessment_valid_until = today_bj() - timedelta(days=1)  # 两次之间风评过期
    await db_session.commit()
    resp = await _confirm(client, headers, "advisor1", token)
    data = resp.json()
    assert resp.status_code == 200 and data["code"] == 1005
    assert data["data"]["reason_code"] == "ASSESSMENT_EXPIRED"
    assert await ready.txns("cust1") == []


async def test_confirm_rechecks_ownership(ready, db_session, events):
    """确认前客户改划给别的顾问：原经办人确认时对象级授权不过。"""
    svc = OrderService(db_session)
    op = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.product.id, amount="20000")
    pending = await svc.submit(ready.p("advisor1"), op, idempotency_key=new_key())
    prof = (
        await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == ready.cid("cust1")))
    ).one()
    prof.advisor_id = ready.cid("advisor2")
    await db_session.commit()
    with pytest.raises(ForbiddenError):
        await svc.confirm(ready.p("advisor1"), pending.pending_confirm.confirm_token)
    assert await ready.txns("cust1") == []


async def test_suitability_failure_at_submit_issues_no_token(ready, db_session, events):
    svc = OrderService(db_session)
    op = PurchaseOp(customer_id=ready.cid("cust1"), product_id=ready.risky.id, amount="20000")
    with pytest.raises(BusinessError) as exc:
        await svc.submit(ready.p("advisor1"), op, idempotency_key=new_key(), session_id="sess-x")
    assert exc.value.code == 1005
    assert await ConfirmStore().latest_token("sess-x") is None
