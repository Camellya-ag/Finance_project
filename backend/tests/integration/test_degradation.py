"""降级路径与启动补偿。"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.agents.customer import FALLBACK_TEXT
from app.ai.rag.retrieval import retriever as rag_module
from app.ai.rag.retrieval.retriever import RagRetriever
from app.service import events, risk_engine
from tests.chat.conftest import new_sid


async def test_llm_retry_then_backup(llm):
    llm.main.fail = None
    llm.backup.answer = lambda messages: "备用模型回复"
    result = await llm.client.chat([{"role": "user", "content": "你好"}])
    assert result.content == "备用模型回复"
    assert result.used_backup
    assert llm.sleeps == [1, 2, 4]
    assert len(llm.main.model_calls) == 4
    assert len(llm.backup.model_calls) == 1


@pytest.mark.db
async def test_llm_retry_and_fallback_at_chat_entry(client, tokens, llm):
    llm.main.fail = None
    llm.backup.fail = None
    response = await client.post(
        "/api/chat", json={"session_id": new_sid(), "agent_type": "customer", "message": "你好"},
        headers=tokens["cust1"],
    )
    assert response.status_code == 200
    assert response.json()["data"]["reply"] == FALLBACK_TEXT
    assert llm.sleeps == [1, 2, 4]
    assert len(llm.main.model_calls) == 4
    assert len(llm.backup.model_calls) == 1


@pytest.mark.parametrize("failure", ["embedding", "milvus"])
async def test_rag_degrades_to_keyword_search(failure, monkeypatch, caplog):
    embed = SimpleNamespace(embed_query=AsyncMock(return_value=[0.1]))
    store = SimpleNamespace(search=AsyncMock(return_value=[]))
    if failure == "embedding":
        embed.embed_query.side_effect = RuntimeError("embedding failed")
    else:
        async def timeout(*args, **kwargs):
            await asyncio.sleep(3)
            return []
        store.search.side_effect = timeout

    @asynccontextmanager
    async def session():
        yield object()

    keyword = AsyncMock(return_value=[])
    monkeypatch.setattr(rag_module, "keyword_search", keyword)
    settings = SimpleNamespace(EMBEDDING_TIMEOUT_SECONDS=1, MILVUS_TIMEOUT_SECONDS=2)
    result = await RagRetriever(embed, store, session, settings).retrieve("基金", collection="faq")
    assert result.degraded == [failure]
    keyword.assert_awaited_once()
    assert f"degraded={failure}" in caplog.text


@pytest.mark.parametrize("fail", [False, True])
async def test_startup_compensation_precedes_subscription(fail, monkeypatch, caplog):
    calls = []

    async def compensate():
        calls.append("流水补偿")
        if fail:
            raise RuntimeError("补偿失败")

    async def alerts():
        calls.append("预警补偿")

    class PubSub:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def subscribe(self, *args):
            calls.append("订阅")
            raise asyncio.CancelledError

    monkeypatch.setattr(risk_engine, "compensate_unmonitored", compensate)
    monkeypatch.setattr(events, "compensate_alerts", alerts)
    monkeypatch.setattr(events, "get_redis", lambda: SimpleNamespace(pubsub=PubSub))
    with pytest.raises(asyncio.CancelledError):
        await events.consume_forever()
    assert calls == ["流水补偿", "预警补偿", "订阅"]
    if fail:
        assert "启动流水监测补偿失败" in caplog.text
