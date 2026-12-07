"""知识回答的模型标记在流式和非流式下均不会泄露。"""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.ai.prompts.customer import FALLBACK_MARKER, KNOWLEDGE_PROMPT
from app.ai.workflows.customer_graph import FALLBACK_TEXT, _generate
from app.core.mask import PlaceholderMasker
from app.model.entities import SysRole
from tests.chat.conftest import new_sid, parse_sse
from tests.conftest import World, _add_user, login


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("text", "fallback"),
    [
        ("根据资料，起投金额为1000元。确认吗？是！\n可以。", False),
        (f"  {FALLBACK_MARKER}\n", True),
        (f"资料不足 {FALLBACK_MARKER} 建议拨打热线", True),
    ],
)
async def test_knowledge_fallback_marker(llm, stream, text, fallback):
    llm.main.answer = lambda _messages: text
    llm.main.stream_chunks = [text[:7], text[7:15], text[15:]]
    ctx = SimpleNamespace(llm=llm.client, masker=PlaceholderMasker(), stream=stream, add_degraded=lambda _: None)
    refs = [{"source": "资料"}]
    result = await _generate(
        ctx,
        KNOWLEDGE_PROMPT,
        {"references": "资料", "history": [], "question": "起投？"},
        suffix="\n\n参考来源：资料",
        refs=refs,
        intent="产品咨询",
        check_fallback=True,
    )
    parts = [part async for part in result.stream] if result.stream is not None else []
    output = "".join(parts) if parts else result.text
    assert output == (FALLBACK_TEXT if fallback else text + "\n\n参考来源：资料")
    if stream and not fallback:
        assert parts == ["根据资料，起投金额为1000元。", "确认吗？", "是！", "\n", "可以。", "\n\n参考来源：资料"]
    assert result.extras["fallback"] is fallback
    assert result.source_references == ([] if fallback else refs)
    assert result.extras["sources"] == ([] if fallback else refs)
    assert FALLBACK_MARKER not in output


async def test_stream_never_emits_split_marker(client, db_session, redis_clean, llm, retriever):
    world = World()
    world.roles = {role.code: role for role in (await db_session.scalars(select(SysRole))).all()}
    await _add_user(db_session, world, "marker_customer", "customer")
    headers = {"Authorization": f"Bearer {await login(client, 't_marker_customer')}"}
    llm.script({"起投": ("产品咨询", 0.9)})
    llm.main.stream_chunks = ["  [KNOW", "LEDGE_INSUF", "FICIENT]  "]
    response = await client.post(
        "/api/chat/stream", json={"session_id": new_sid(), "message": "起投多少", "agent_type": "customer"},
        headers=headers,
    )
    assert response.status_code == 200
    events = parse_sse(response.text)
    text = "".join(json.loads(data)["text"] for event, data in events if event == "delta")
    final = json.loads(next(data for event, data in events if event == "final"))
    assert text == final["reply"] == FALLBACK_TEXT
    assert final["fallback"] is True
    assert final["sources"] == final["source_references"] == []
    assert "KNOW" not in response.text
