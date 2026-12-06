"""客服边界及低置信可疑意图。"""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.model.entities import FinRiskAlert
from tests.chat.conftest import new_sid

pytestmark = pytest.mark.db


async def test_low_confidence_questions_count_and_record(client, tokens, llm, db_session, monkeypatch):
    llm.script({"转账限额": ("FAQ", 0.2)})
    published = AsyncMock(return_value=True)
    monkeypatch.setattr("app.ai.workflows.customer_graph.publish_event", published)
    sid = new_sid()
    query = select(FinRiskAlert).where(FinRiskAlert.session_id == sid)
    for count in range(1, 4):
        response = await client.post(
            "/api/chat", json={"session_id": sid, "agent_type": "customer", "message": "转账限额是多少？"},
            headers=tokens["cust1"],
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["confidence"] == 0.2
        alerts = (await db_session.scalars(query)).all()
        assert len(alerts) == (1 if count == 3 else 0)
    published.assert_awaited_once()


@pytest.mark.parametrize(
    "message", ["'; DROP TABLE sys_user; --", "<script>alert('测试')</script>", "引号 ' \" 反斜线 \\"]
)
@pytest.mark.parametrize("agent_type", ["customer", "analyst", "operator"])
async def test_special_characters_do_not_crash(client, tokens, llm, message, agent_type):
    response = await client.post(
        "/api/chat", json={"session_id": new_sid(), "agent_type": agent_type, "message": message},
        headers=tokens["cust1" if agent_type == "customer" else "advisor1"],
    )
    assert response.status_code == 200
    assert response.json()["data"]["reply"]
