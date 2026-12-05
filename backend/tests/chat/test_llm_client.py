"""LLM 客户端：重试、切备用、1001、无 Key、占位符脱敏与流式还原（架构 4.9、4.10，FR-806）。

前半部分用 conftest 的假传输层测 LLMClient 的编排；中间经 ChatOpenAI → openai SDK → httpx.MockTransport
测真实传输层（不联网）；最后测 chat_model() 返回的 LangChain Runnable。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import json

import httpx
import pytest

from app.ai.llm.client import (
    ChatOpenAITransport,
    LLMClient,
    LLMResult,
    LLMUnavailableError,
    Provider,
)
from app.core.exceptions import BizCode

MSGS = [{"role": "user", "content": "你好"}]


async def test_retries_main_1_2_4_then_backup(llm):
    llm.main.fail = None  # 主模型一直失败
    llm.main.answer = lambda m: "main"
    llm.backup.answer = lambda m: "来自备用"
    res = await llm.client.chat(MSGS)
    assert res.content == "来自备用"
    assert res.used_backup is True
    assert res.model == "backup-model"
    assert llm.sleeps == [1.0, 2.0, 4.0]
    assert llm.main.model_calls == ["main-model"] * 4  # 首次 + 重试 3 次
    assert llm.backup.model_calls == ["backup-model"]


async def test_main_recovers_during_retry(llm):
    llm.main.fail = 2
    res = await llm.client.chat(MSGS)
    assert res.used_backup is False
    assert llm.sleeps == [1.0, 2.0]
    assert llm.backup.model_calls == []


async def test_both_fail_raises_1001(llm):
    llm.main.fail = None
    llm.backup.fail = None
    with pytest.raises(LLMUnavailableError) as ei:
        await llm.client.chat(MSGS)
    assert ei.value.code == BizCode.LLM_FAILED == 1001
    assert ei.value.http_status == 200
    assert llm.sleeps == [1.0, 2.0, 4.0]


async def test_no_api_key_fails_clearly_without_network_or_sleep():
    sleeps: list[float] = []

    async def _sleep(s: float) -> None:
        sleeps.append(s)

    client = LLMClient(
        [
            Provider("deepseek", "m1", ChatOpenAITransport("", "https://invalid.example", "DeepSeek")),
            Provider("dashscope", "m2", ChatOpenAITransport("", "https://invalid.example", "百炼")),
        ],
        sleep=_sleep,
    )
    with pytest.raises(LLMUnavailableError) as ei:
        await client.chat(MSGS)
    assert ei.value.code == 1001
    assert sleeps == []  # 没配 Key 不重试
    with pytest.raises(LLMUnavailableError):
        async for _ in client.stream_chat(MSGS):
            pass


async def test_import_does_not_require_keys():
    from app.ai.llm.client import build_default_client

    assert build_default_client() is not None  # 构造不联网、不因空 Key 报错


async def test_outgoing_text_uses_placeholders_and_reply_is_restored(llm):
    seen: list[list[dict]] = []

    async def _chat(**kw):
        seen.append(kw["messages"])
        return LLMResult(content="已记录手机 <PHONE_1 尾号5678>，身份证 <IDCARD_1>。")

    llm.main.chat = _chat  # type: ignore[method-assign]
    res = await llm.client.chat([{"role": "user", "content": "我的手机13812345678，身份证110101199003071234"}])
    sent = seen[0][0]["content"]
    assert "13812345678" not in sent
    assert "110101199003071234" not in sent
    assert "<PHONE_1 尾号5678>" in sent
    assert res.content == "已记录手机 13812345678，身份证 110101199003071234。"


async def test_stream_restores_placeholder_split_across_chunks(llm):
    llm.main.stream_chunks = ["手机号是 <PHO", "NE_1 尾号", "5678>，", "请核对。"]
    stream = llm.client.stream_chat([{"role": "user", "content": "我的手机13812345678"}])
    text = "".join([c async for c in stream])
    assert text == "手机号是 13812345678，请核对。"
    assert stream.used_backup is False


async def test_stream_retries_before_first_token_then_backup(llm):
    llm.main.fail = None
    llm.backup.stream_chunks = ["备", "用"]
    stream = llm.client.stream_chat(MSGS)
    assert "".join([c async for c in stream]) == "备用"
    assert stream.used_backup is True
    assert llm.sleeps == [1.0, 2.0, 4.0]


async def test_stream_failure_after_output_started_raises_1001(llm):
    llm.main.stream_chunks = ["甲", "乙", "丙"]
    llm.main.stream_fail_after = 1
    got = []
    with pytest.raises(LLMUnavailableError):
        async for c in llm.client.stream_chat(MSGS):
            got.append(c)
    assert got == ["甲"]  # 已经输出的内容不会换模型重来
    assert llm.backup.model_calls == []


async def test_chat_json_parses_fenced_json(llm):
    async def _chat(**kw):
        return LLMResult(content='```json\n{"a": 1}\n```')

    llm.main.chat = _chat  # type: ignore[method-assign]
    data, _ = await llm.client.chat_json(MSGS)
    assert data == {"a": 1}


# ---------------------------------------------------------------------------
# 传输层：经 ChatOpenAI → openai SDK → HTTP 全链路（httpx.MockTransport，不联网）
# ---------------------------------------------------------------------------
class FakeOpenAIServer:
    """假的 OpenAI 兼容服务：按脚本返回错误状态码、普通 JSON 或 SSE 流，并记录每个请求体。"""

    def __init__(self, model: str) -> None:
        self.model = model
        self.requests: list[dict] = []
        self.statuses: list[int] = []  # 依次返回的错误状态码，用完后返回 200
        self.content = "好的"
        self.tool_calls: list[dict] | None = None
        self.chunks: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if self.statuses:
            code = self.statuses.pop(0)
            return httpx.Response(code, json={"error": {"message": "boom", "type": "server_error"}})
        if body.get("stream"):
            lines = []
            for c in self.chunks:
                chunk = {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": self.model,
                    "choices": [{"index": 0, "delta": {"content": c}, "finish_reason": None}],
                }
                lines.append(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n")
            lines.append("data: [DONE]\n\n")
            return httpx.Response(200, text="".join(lines), headers={"content-type": "text/event-stream"})
        msg: dict = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            msg = {"role": "assistant", "content": None, "tool_calls": self.tool_calls}
        return httpx.Response(
            200,
            json={
                "id": "r1",
                "object": "chat.completion",
                "created": 0,
                "model": self.model,
                "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )

    def transport(self, name: str) -> ChatOpenAITransport:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return ChatOpenAITransport("sk-test", "http://llm.test/v1", name, http_async_client=http)


@pytest.fixture
def servers():
    main, backup = FakeOpenAIServer("deepseek-chat"), FakeOpenAIServer("qwen-plus")
    sleeps: list[float] = []

    async def _sleep(s: float) -> None:
        sleeps.append(s)

    client = LLMClient(
        [Provider("deepseek", "deepseek-chat", main.transport("DeepSeek")), Provider("dashscope", "qwen-plus", backup.transport("百炼"))],
        retry_delays=(1.0, 2.0, 4.0),
        sleep=_sleep,
    )
    return main, backup, client, sleeps


async def test_chatopenai_json_mode_and_params_reach_http_request(servers):
    main, _, client, _ = servers
    main.content = '{"intent": "FAQ"}'
    data, res = await client.chat_json(MSGS, temperature=0.3)
    assert data == {"intent": "FAQ"}
    body = main.requests[0]
    assert body["response_format"] == {"type": "json_object"}
    assert body["model"] == "deepseek-chat"
    assert body["temperature"] == 0.3
    assert body["messages"] == [{"role": "user", "content": "你好"}]
    assert res.usage == {"prompt_tokens": 3, "completion_tokens": 2}
    assert res.used_backup is False


async def test_chatopenai_tools_are_bound_and_tool_calls_restored(servers):
    main, _, client, _ = servers
    tools = [{"type": "function", "function": {"name": "lookup", "description": "查客户", "parameters": {"type": "object", "properties": {"phone": {"type": "string"}}}}}]
    main.tool_calls = [{"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": '{"phone": "<PHONE_1 尾号5678>"}'}}]
    res = await client.chat([{"role": "user", "content": "查一下13812345678"}], tools=tools, tool_choice="required")
    body = main.requests[0]
    assert body["tools"][0]["function"]["name"] == "lookup"
    assert body["tool_choice"] == "required"
    assert "13812345678" not in json.dumps(body, ensure_ascii=False)
    assert res.tool_calls == [{"id": "call_1", "name": "lookup", "arguments": '{"phone": "13812345678"}'}]


async def test_chatopenai_5xx_retries_1_2_4_then_backup(servers):
    main, backup, client, sleeps = servers
    main.statuses = [503] * 4
    backup.content = "备用回答"
    res = await client.chat(MSGS)
    assert res.content == "备用回答"
    assert res.used_backup is True and res.model == "qwen-plus"
    assert sleeps == [1.0, 2.0, 4.0]
    assert len(main.requests) == 4 and len(backup.requests) == 1  # max_retries=0：SDK 自己不重试


async def test_chatopenai_401_skips_retry_and_switches_to_backup(servers):
    main, backup, client, sleeps = servers
    main.statuses = [401]
    res = await client.chat(MSGS)
    assert res.used_backup is True
    assert sleeps == [] and len(main.requests) == 1


async def test_chatopenai_both_fail_raises_1001(servers):
    main, backup, client, sleeps = servers
    main.statuses = [500] * 4
    backup.statuses = [429]
    with pytest.raises(LLMUnavailableError) as ei:
        await client.chat(MSGS)
    assert ei.value.code == 1001
    assert sleeps == [1.0, 2.0, 4.0]


async def test_chatopenai_stream_restores_split_placeholder(servers):
    main, _, client, _ = servers
    main.chunks = ["手机号是 <PHO", "NE_1 尾号", "5678>，", "请核对。"]
    stream = client.stream_chat([{"role": "user", "content": "我的手机13812345678"}])
    text = "".join([c async for c in stream])
    assert text == "手机号是 13812345678，请核对。"
    assert main.requests[0]["stream"] is True
    assert "13812345678" not in main.requests[0]["messages"][0]["content"]
    assert stream.model == "deepseek-chat" and stream.used_backup is False


async def test_chatopenai_stream_retries_before_first_chunk(servers):
    main, backup, client, sleeps = servers
    main.statuses = [502] * 4
    backup.chunks = ["备", "用"]
    stream = client.stream_chat(MSGS)
    assert "".join([c async for c in stream]) == "备用"
    assert stream.used_backup is True
    assert sleeps == [1.0, 2.0, 4.0]


# ---------------------------------------------------------------------------
# chat_model()：LangChain Runnable
# ---------------------------------------------------------------------------
async def test_chat_model_works_in_lcel_with_failover(llm):
    from langchain_core.output_parsers import StrOutputParser
    from langchain_core.prompts import ChatPromptTemplate

    llm.main.fail = None
    llm.backup.answer = lambda m: f"收到：{m[-1]['content']}"
    prompt = ChatPromptTemplate.from_messages([("system", "你是客服"), ("human", "{q}")])
    chain = prompt | llm.client.chat_model() | StrOutputParser()
    assert await chain.ainvoke({"q": "起投金额"}) == "收到：起投金额"
    assert llm.sleeps == [1.0, 2.0, 4.0]
    assert llm.backup.generate_calls[0][0] == {"role": "system", "content": "你是客服"}

    ai = await llm.client.chat_model().ainvoke("你好")
    assert ai.response_metadata["used_backup"] is True
    assert ai.response_metadata["model_name"] == "backup-model"


async def test_chat_model_masks_and_restores_with_shared_masker(llm):
    from app.core.mask import PlaceholderMasker

    seen: list[list[dict]] = []

    async def _chat(**kw):
        seen.append(kw["messages"])
        return LLMResult(content="已记录 <PHONE_1 尾号5678>")

    llm.main.chat = _chat  # type: ignore[method-assign]
    ai = await llm.client.chat_model(masker=PlaceholderMasker()).ainvoke("我的手机13812345678")
    assert "13812345678" not in seen[0][0]["content"]
    assert ai.content == "已记录 13812345678"


async def test_chat_model_astream_yields_restored_chunks(llm):
    llm.main.stream_chunks = ["手机号是 <PHO", "NE_1 尾号5678>", "。"]
    pieces = [c.content async for c in llm.client.chat_model().astream("我的手机13812345678")]
    assert "".join(pieces) == "手机号是 13812345678。"


async def test_chat_model_bind_tools_and_json_mode_are_passed_through(llm):
    from langchain_core.tools import tool

    captured: list[dict] = []

    async def _chat(**kw):
        captured.append(kw)
        if kw.get("tools"):
            return LLMResult(content="", tool_calls=[{"id": "c1", "name": "get_nav", "arguments": '{"code": "A001"}'}])
        return LLMResult(content='{"ok": true}')

    llm.main.chat = _chat  # type: ignore[method-assign]

    @tool
    def get_nav(code: str) -> str:
        """查询产品净值。"""
        return code

    ai = await llm.client.chat_model().bind_tools([get_nav]).ainvoke("查 A001 的净值")
    assert captured[0]["tools"][0]["function"]["name"] == "get_nav"
    assert captured[0]["json_mode"] is False
    assert ai.tool_calls == [{"name": "get_nav", "args": {"code": "A001"}, "id": "c1", "type": "tool_call"}]

    out = await llm.client.chat_model().bind(response_format={"type": "json_object"}).ainvoke("给 JSON")
    assert captured[1]["json_mode"] is True and json.loads(out.content) == {"ok": True}
    await llm.client.chat_model(json_mode=True).ainvoke("给 JSON")
    assert captured[2]["json_mode"] is True


async def test_chat_model_with_structured_output(llm):
    from pydantic import BaseModel

    class Intent(BaseModel):
        intent: str
        confidence: float

    captured: list[dict] = []

    async def _chat(**kw):
        captured.append(kw)
        return LLMResult(content="", tool_calls=[{"id": "c1", "name": "Intent", "arguments": '{"intent": "FAQ", "confidence": 0.9}'}])

    llm.main.chat = _chat  # type: ignore[method-assign]
    out = await llm.client.chat_model().with_structured_output(Intent).ainvoke("申购后多久确认")
    assert out == Intent(intent="FAQ", confidence=0.9)
    assert captured[0]["tool_choice"] is not None


async def test_chat_model_both_fail_raises_1001(llm):
    llm.main.fail = None
    llm.backup.fail = None
    with pytest.raises(LLMUnavailableError):
        await llm.client.chat_model().ainvoke("你好")
