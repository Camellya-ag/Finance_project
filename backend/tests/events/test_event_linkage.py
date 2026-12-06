"""事件消费和跨智能体联动的回归测试。"""

import json
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from redis.exceptions import ResponseError
from sqlalchemy import select

from app.ai.agents.base import AgentContext, AgentRequest
from app.ai.agents.customer import CustomerAgent
from app.ai.workflows.customer_graph import record_suspicious, suspicious_topic
from app.core.database import get_redis
from app.core.security import policy as policy_mod
from app.core.security.principal import principal_from_user
from app.model.entities import BizWorkOrder, FinRiskAlert
from app.model.events import RiskAlertPayload
from app.service import events
from app.service.notifications import _NOTIFY_LUA, list_notifications
from tests.conftest import login

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def isolate_agent_capabilities(monkeypatch):
    monkeypatch.setattr(policy_mod, "AGENT_CAPABILITIES", {})


@pytest.mark.parametrize(
    ("text", "expected"),
    [("转账限额是多少", "转账限额"), ("可以分笔转账吗", "拆分转账"),
     ("如何避免大额报告", "规避大额报告"), ("怎么购买基金", None)],
)
def test_suspicious_topic(text, expected):
    assert suspicious_topic(text) == expected


async def test_compensation_and_duplicate_delivery(db_session, world, monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.done = set()
            self.lists = {}

        async def exists(self, key):
            return key in self.done

        async def eval(self, script, count, *args):
            keys = args[:count]
            if keys[0] in self.done:
                return 0
            for key in keys[1:]:
                self.lists.setdefault(key, []).insert(0, args[count])
                del self.lists[key][100:]
            self.done.add(keys[0])
            return 1

        async def lrange(self, key, start, end):
            return self.lists.get(key, [])[start:end + 1]

    redis = FakeRedis()
    monkeypatch.setattr(events, "get_redis", lambda: redis)
    monkeypatch.setattr("app.service.notifications.get_redis", lambda: redis)
    customer = world.users["cust1"]
    advisor = world.users["advisor1"]
    officer = world.users["risk"]
    alert = FinRiskAlert(
        alert_no=f"T{uuid4().hex[:20]}", customer_id=customer.id, alert_source="规则命中",
        alert_type="疑似洗钱", alert_level="高", confidence=Decimal("0.85"), trigger_rules=["RW-001"],
        history_hits=[], transaction_ids=[],
    )
    db_session.add(alert)
    await db_session.flush()

    @asynccontextmanager
    async def session():
        yield db_session

    monkeypatch.setattr("app.core.database.get_sessionmaker", lambda: session)
    await events.compensate_alerts()
    payload = RiskAlertPayload(alert_id=alert.id, alert_no=alert.alert_no, customer_id=customer.id,
                               alert_level="red", confidence=0.85, rule_ids=["RW-001"],
                               alert_source="规则命中", transaction_ids=[])
    assert not await events.consume_event(events.build_envelope("risk_alert", "risk", payload))
    for user_id in (advisor.id, officer.id):
        entries = [x for x in await list_notifications(user_id) if x["ref_id"] == alert.id]
        assert len(entries) == 1
        assert entries[0]["customer"] == "张*"


async def test_failed_consumption_leaves_no_marker_and_can_retry(db_session, world, monkeypatch):
    redis = SimpleNamespace(exists=AsyncMock(return_value=False), eval=AsyncMock(return_value=1))
    monkeypatch.setattr(events, "get_redis", lambda: redis)
    monkeypatch.setattr("app.service.notifications.get_redis", lambda: redis)

    @asynccontextmanager
    async def session():
        yield db_session

    monkeypatch.setattr("app.core.database.get_sessionmaker", lambda: session)
    payload = RiskAlertPayload(alert_id=123, alert_no="TEST", customer_id=2**62, alert_level="red",
                               confidence=0.85, rule_ids=["RW-001"], alert_source="规则命中", transaction_ids=[])
    with pytest.raises(ValueError, match="客户不存在"):
        await events.consume_event(events.build_envelope("risk_alert", "risk", payload))
    redis.eval.assert_not_awaited()
    payload.customer_id = world.users["cust1"].id
    assert await events.consume_event(events.build_envelope("risk_alert", "risk", payload))
    redis.eval.assert_awaited_once()


async def test_third_question_creates_one_alert(db_session, world, monkeypatch):
    customer = world.users["cust1"]
    sid = str(uuid4())
    redis = get_redis()
    publish = AsyncMock(return_value=True)
    monkeypatch.setattr("app.ai.workflows.customer_graph.publish_event", publish)
    ctx = AgentContext(
        request=AgentRequest(session_id=sid, message="转账限额是多少？", principal=principal_from_user(customer)),
        db=db_session, stream=False, agent=CustomerAgent(),
    )
    runtime = SimpleNamespace(context=SimpleNamespace(ctx=ctx))
    try:
        for _ in range(2):
            await record_suspicious({}, runtime)
        query = select(FinRiskAlert).where(FinRiskAlert.session_id == sid)
        assert (await db_session.scalars(query)).all() == []
        await record_suspicious({}, runtime)
        await record_suspicious({}, runtime)
        alerts = (await db_session.scalars(query)).all()
        assert len(alerts) == 1
        assert alerts[0].alert_level == "低"
        assert alerts[0].confidence == Decimal("0.40")
        assert alerts[0].trigger_rules == []
        assert (await db_session.scalars(select(BizWorkOrder).where(BizWorkOrder.alert_id == alerts[0].id))).all() == []
        other_sid = str(uuid4())
        ctx.request.session_id = other_sid
        try:
            await record_suspicious({}, runtime)
            other_alerts = await db_session.scalars(select(FinRiskAlert).where(FinRiskAlert.session_id == other_sid))
            assert other_alerts.all() == []
        finally:
            await redis.delete(f"session:{other_sid}:meta")
        publish.assert_awaited_once()
    finally:
        await redis.delete(f"session:{sid}:meta")


async def test_notification_api_uses_authenticated_user(client, world, monkeypatch):
    fetch = AsyncMock(return_value=[])
    monkeypatch.setattr("app.api.notification.list_notifications", fetch)
    token = await login(client, world.users["advisor1"].username)
    response = await client.get(
        "/api/notifications?user_id=999999&since=2026-12-06T10:00:00%2B08:00",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert fetch.await_args.args[0] == world.users["advisor1"].id
    assert fetch.await_args.args[1] == datetime.fromisoformat("2026-12-06T10:00:00+08:00")
    customer_token = await login(client, world.users["cust1"].username)
    denied = await client.get("/api/notifications", headers={"Authorization": f"Bearer {customer_token}"})
    assert denied.status_code == 403


async def test_invalid_recipient_key_does_not_partially_write():
    redis = get_redis()
    token = uuid4().hex
    marker, good, bad = (f"test:{token}:{part}" for part in ("marker", "good", "bad"))
    try:
        await redis.set(bad, "错误类型")
        with pytest.raises(ResponseError, match="通知键类型错误"):
            await redis.eval(_NOTIFY_LUA, 3, marker, good, bad, "{}")
        assert not await redis.exists(marker)
        assert not await redis.exists(good)
    finally:
        await redis.delete(marker, good, bad)


async def test_notification_trim_and_since():
    redis = get_redis()
    token = uuid4().hex
    user_id = int(token[:12], 16)
    key = f"notify:{user_id}"
    consumed = [f"test:consumed:{token}:{n}" for n in range(105)]
    try:
        for n, dedup in enumerate(consumed):
            item = {"type": "risk_alert", "title": "预警", "customer": "张*", "ref_id": n,
                    "create_time": "2026-12-06T10:00:00+08:00" if n < 103 else "2026-12-06T11:00:00+08:00"}
            await redis.eval(_NOTIFY_LUA, 2, dedup, key, json.dumps(item, ensure_ascii=False))
        items = await list_notifications(user_id)
        assert len(items) == 100
        assert items[0]["ref_id"] == 104 and items[-1]["ref_id"] == 5
        filtered = await list_notifications(user_id, datetime.fromisoformat("2026-12-06T10:30:00+08:00"))
        assert [x["ref_id"] for x in filtered] == [104, 103]
        assert await redis.ttl(key) > 6 * 86400
    finally:
        await redis.delete(key, *consumed)
