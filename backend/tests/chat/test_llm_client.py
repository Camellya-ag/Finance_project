"""LLM 客户端：重试、切备用、1001、无 Key、占位符脱敏与流式还原（架构 4.9、4.10，FR-806）。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest

from app.ai.llm.client import (
    LLMClient,
    LLMResult,
    LLMUnavailableError,
    OpenAICompatTransport,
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
            Provider("deepseek", "m1", OpenAICompatTransport("", "https://invalid.example", "DeepSeek")),
            Provider("dashscope", "m2", OpenAICompatTransport("", "https://invalid.example", "百炼")),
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
