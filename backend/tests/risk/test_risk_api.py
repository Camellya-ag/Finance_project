"""POST /api/risk/monitor（API 2.8）：风控专员、管理员可用，其他角色 403；同一流水再次提交返回 already_monitored。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.model.entities import FinRiskAlert, FinTransaction

pytestmark = pytest.mark.db

URL = "/api/risk/monitor"


def _new_txn(ready, **kw) -> dict:
    body = {
        "customer_id": ready.cid("cust1"),
        "transaction_type": "转账",
        "direction": "转出",
        "amount": "100",
        "counterparty_account": "6222000033334444",
        "counterparty_name": "某某",
        "counterparty_region": "中国大陆",
        "timestamp": "2026-12-04T10:15:00+08:00",
    }
    body.update(kw)
    return body


@pytest.mark.parametrize(("role", "status"), [("risk", 200), ("admin", 200), ("advisor1", 403),
                                              ("manager1", 403), ("cust1", 403)])
async def test_monitor_roles(client, ready, headers, events, pending_clean, db_session, role, status):
    resp = await client.post(URL, json=_new_txn(ready), headers=await headers(role))
    assert resp.status_code == status, resp.text
    count = await db_session.scalar(
        select(func.count()).select_from(FinTransaction).where(
            FinTransaction.customer_id == ready.cid("cust1"), FinTransaction.source == "监测提交"
        )
    )
    assert count == (1 if status == 200 else 0)


async def test_resubmit_returns_already_monitored(client, ready, headers, events, pending_clean, db_session):
    h = await headers("risk")
    first = await client.post(URL, json=_new_txn(ready, amount="10000", counterparty_region="伊朗"), headers=h)
    data = first.json()["data"]
    assert first.status_code == 200 and data["already_monitored"] is False
    assert [x["rule_id"] for x in data["hits"]] == ["RW-011"] and data["alert"]["alert_level"] == "red"
    txn = await db_session.get(FinTransaction, data["transaction_id"])
    assert txn.source == "监测提交" and txn.monitored_at is not None
    assert txn.trade_time.isoformat() == "2026-12-04T10:15:00"

    again = await client.post(URL, json={"transaction_id": data["transaction_id"]}, headers=await headers("admin"))
    replay = again.json()["data"]
    assert again.status_code == 200 and replay["already_monitored"] is True
    assert replay["hits"] == data["hits"] and replay["alert"] == data["alert"]
    alerts = await db_session.scalar(
        select(func.count()).select_from(FinRiskAlert).where(FinRiskAlert.customer_id == ready.cid("cust1"))
    )
    assert alerts == 1 and len(events.of("risk_alert")) == 1

    both = await client.post(URL, json={"transaction_id": data["transaction_id"], "amount": "1"}, headers=h)
    assert both.status_code == 400
