"""统一入口与会话边界。"""

import pytest

from app.ai.memory.short_term import get_short_term_memory
from tests.chat.conftest import new_sid
from tests.conftest import _add_user

pytestmark = pytest.mark.db


@pytest.mark.parametrize("agent_type", ["customer", "advisor", "analyst", "operator", "risk"])
async def test_five_agents_answer_through_unified_entry(client, tokens, llm, retriever, agent_type):
    response = await client.post(
        "/api/chat", json={"session_id": new_sid(), "agent_type": agent_type, "message": "你好"},
        headers=tokens["advisor1" if agent_type == "operator" else "admin"],
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["agent_type"] == agent_type
    assert data["reply"]


async def test_customer_without_profile_is_told_to_assess(client, tokens, llm, retriever, db_session, world):
    customer = await _add_user(db_session, world, "integration_no_profile", "customer")
    llm.script({"推荐": ("产品推荐", 0.95)})
    response = await client.post(
        "/api/chat", json={"session_id": new_sid(), "agent_type": "advisor", "message": "帮客户推荐产品",
                          "customer_id": customer.id}, headers=tokens["admin"],
    )
    assert response.status_code == 200, response.text
    assert "风险测评" in response.json()["data"]["reply"]


async def test_twenty_first_turn_trims_early_history(client, tokens, llm, retriever):
    llm.script({"标记": ("闲聊", 0.95)})
    sid = new_sid()
    for turn in range(1, 22):
        message = f"标记{turn} " + "基金风险收益" * 90
        response = await client.post(
            "/api/chat", json={"session_id": sid, "agent_type": "customer", "message": message},
            headers=tokens["cust1"],
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["turn_no"] == turn
        assert response.json()["data"]["reply"]
    history = await get_short_term_memory().recall(sid)
    assert history and history[-1]["turn_no"] == 21
    assert all(item["turn_no"] > 1 for item in history)
