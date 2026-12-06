"""并发会话使用真实短期记忆，归档用替身避免共享事务的保存点竞争。"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.ai.memory.short_term import get_short_term_memory
from tests.chat.conftest import new_sid

pytestmark = pytest.mark.db


async def test_ten_sessions_do_not_share_context(client, tokens, llm, retriever, db_session, world, monkeypatch):
    llm.script({"会话标识": ("闲聊", 0.95)})
    llm.main.answer = lambda messages: " ".join(str(item["content"]) for item in messages[1:])
    archive = AsyncMock(return_value=True)
    monkeypatch.setattr("app.ai.workflows.base_graph.write_archive_row", archive)
    sids = [new_sid() for _ in range(10)]
    memory = get_short_term_memory()
    for sid in sids:
        await memory.ensure_session(sid, world.users["cust1"].id, db_session)

    async def send(i, turn):
        return await client.post(
            "/api/chat", json={"session_id": sids[i], "agent_type": "customer",
                               "message": f"会话标识唯一编号{i:02d} 第{turn}轮"},
            headers=tokens["cust1"],
        )

    for turn in (1, 2):
        responses = await asyncio.gather(*(send(i, turn) for i in range(10)))
        for i, response in enumerate(responses):
            assert response.status_code == 200, response.text
            reply = response.json()["data"]["reply"]
            assert f"唯一编号{i:02d}" in reply
            assert f"第{turn}轮" in reply
            if turn == 2:
                assert "第1轮" in reply
            assert all(f"唯一编号{j:02d}" not in reply for j in range(10) if j != i)
    assert archive.await_count == 40
