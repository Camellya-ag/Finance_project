"""校验 tool_call_flow 各步 request_body.messages 条数。根目录: python scripts/test_tool_flow_steps.py"""

import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.core.responses.responses import ok
from app.ai.agents.chat_agent.schemas import DeepSeekChatMessage, DeepSeekChatRequest
from app.ai.llm.providers import deepseek as dm
from app.ai.llm.providers.deepseek import DeepSeekService


def test_flow_message_counts_mock():
    key_dir = Path(__file__).resolve().parents[2] / "key"
    key_file = key_dir / "deepseek.key"
    if not key_file.is_file():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_text("test-key", encoding="utf-8")
    dm._KEY_FILE = key_file

    calls = {"n": 0}

    def fake_post(url, json, headers, timeout):
        calls["n"] += 1
        msgs = json.get("messages", [])
        roles = [m.get("role") for m in msgs]
        print(f"upstream #{calls['n']}: messages={len(msgs)} roles={roles}")
        if len(msgs) == 2:
            assert roles == ["system", "user"], roles
            body = {
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "get_city_weather",
                                        "arguments": '{"city":"深圳"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        elif len(msgs) == 4:
            assert roles == ["system", "user", "assistant", "tool"], roles
            body = {
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {"content": "深圳晴，26°C。"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        else:
            raise AssertionError(f"unexpected messages length {len(msgs)}: {roles}")

        class Resp:
            ok = True

            def json(self):
                return body

        return Resp()

    async def run():
        svc = DeepSeekService()
        req = DeepSeekChatRequest(
            messages=[DeepSeekChatMessage(role="user", content="深圳今天天气怎么样？")],
        )
        with patch("app.ai.llm.providers.deepseek.requests.post", side_effect=fake_post):
            with patch(
                "app.ai.tools.registry.execute_get_city_weather",
                return_value={"city": "深圳", "temperature_c": 26.0},
            ):
                return await svc.chat(req)

    result = asyncio.run(run())
    flow = result.tool_call_flow or []
    issues: list[str] = []

    request_steps = [s for s in flow if s.phase == "upstream_request"]
    assert len(request_steps) == 2, len(request_steps)

    for i, step in enumerate(request_steps, start=1):
        detail = step.detail or {}
        rb = detail.get("request_body") or {}
        msgs = rb.get("messages") or []
        expected = 2 if i == 1 else 4
        if len(msgs) != expected:
            issues.append(
                f"第{i}轮 upstream_request 快照 messages={len(msgs)}，期望 {expected}；title={step.title!r}",
            )
        print(f"flow 第{i}轮请求: index={step.index} messages={len(msgs)}")

    if issues:
        raise AssertionError("\n".join(issues))

    # 模拟 HTTP 返回前 normalize_datetimes，确保序列化不会把第 1 轮 messages 扩成 4 条
    envelope = ok(result)
    data = envelope.model_dump()["data"]
    flow_json = data.get("tool_call_flow") or []
    req0 = flow_json[0]["detail"]["request_body"]["messages"]
    assert len(req0) == 2, len(req0)

    print("test_tool_flow_steps: ok")


def test_flow_message_counts_stream():
    key_file = Path(__file__).resolve().parents[2] / "key" / "deepseek.key"
    if not key_file.is_file():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_text("test-key", encoding="utf-8")
    dm._KEY_FILE = key_file

    def fake_post(url, json, headers, timeout):
        msgs = json.get("messages", [])
        if len(msgs) == 2:
            body = {
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "get_city_weather",
                                        "arguments": '{"city":"深圳"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        elif len(msgs) == 4:
            body = {
                "model": "deepseek-chat",
                "choices": [{"message": {"content": "深圳晴。"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        else:
            raise AssertionError(len(msgs))

        class Resp:
            ok = True

            def json(self):
                return body

        return Resp()

    async def stream_run():
        svc = DeepSeekService()
        req = DeepSeekChatRequest(
            messages=[DeepSeekChatMessage(role="user", content="深圳今天天气怎么样？")],
            stream=True,
        )
        with patch("app.ai.llm.providers.deepseek.requests.post", side_effect=fake_post):
            with patch(
                "app.ai.tools.registry.execute_get_city_weather",
                return_value={"city": "深圳", "temperature_c": 26.0},
            ):
                return [part async for part in svc.iter_stream(req)]

    chunks = asyncio.run(stream_run())
    meta_line = next(c for c in chunks if "tool_call_flow" in c)
    payload = json.loads(meta_line.strip().removeprefix("data:").strip())
    flow_sse = payload["tool_call_flow"]
    assert len(flow_sse[0]["detail"]["request_body"]["messages"]) == 2
    print("test_tool_flow_steps stream: ok")


def test_chained_weather_divide_mock():
    """链式：get_city_weather → divide_number → 最终回复。"""
    key_file = Path(__file__).resolve().parents[2] / "key" / "deepseek.key"
    if not key_file.is_file():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_text("test-key", encoding="utf-8")
    dm._KEY_FILE = key_file

    calls = {"n": 0}

    def fake_post(url, json, headers, timeout):
        calls["n"] += 1
        msgs = json.get("messages", [])
        n = len(msgs)
        tools = json.get("tools") or []
        tool_names = [t.get("function", {}).get("name") for t in tools if isinstance(t, dict)]
        assert "get_city_weather" in tool_names
        assert "divide_number" in tool_names
        assert "multiply_number" not in tool_names

        if n == 2:
            body = {
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_w",
                                    "type": "function",
                                    "function": {
                                        "name": "get_city_weather",
                                        "arguments": '{"city":"深圳"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        elif n == 4:
            body = {
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_d",
                                    "type": "function",
                                    "function": {
                                        "name": "divide_number",
                                        "arguments": '{"operation":"divide","value":26,"operand":2}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        elif n == 6:
            body = {
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {"content": "深圳晴 26°C，气温除以 2 为 13°C。"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        else:
            raise AssertionError(f"unexpected messages length {n}")

        class Resp:
            ok = True

            def json(self):
                return body

        return Resp()

    async def run():
        svc = DeepSeekService()
        req = DeepSeekChatRequest(
            messages=[
                DeepSeekChatMessage(
                    role="user",
                    content="深圳天气怎么样，天气/2是多少？",
                ),
            ],
        )
        with patch("app.ai.llm.providers.deepseek.requests.post", side_effect=fake_post):
            with patch(
                "app.ai.tools.registry.execute_get_city_weather",
                return_value={"city": "深圳", "temperature_c": 26.0},
            ):
                with patch(
                    "app.ai.tools.registry.execute_divide_number",
                    return_value={"operation": "divide", "value": 26.0, "operand": 2.0, "result": 13.0},
                ):
                    return await svc.chat(req)

    result = asyncio.run(run())
    assert calls["n"] == 3
    flow = result.tool_call_flow or []
    request_steps = [s for s in flow if s.phase == "upstream_request"]
    assert [len((s.detail or {}).get("request_body", {}).get("messages") or []) for s in request_steps] == [
        2,
        4,
        6,
    ]
    exec_names = [
        (s.detail or {}).get("function_name")
        for s in flow
        if s.phase == "tool_execution"
    ]
    assert exec_names == ["get_city_weather", "divide_number"]
    print("test_chained_weather_divide_mock: ok")


class ToolFlowStepsTests(unittest.TestCase):
    def test_flow_message_counts_mock(self) -> None:
        test_flow_message_counts_mock()

    def test_flow_message_counts_stream(self) -> None:
        test_flow_message_counts_stream()

    def test_chained_weather_divide_mock(self) -> None:
        test_chained_weather_divide_mock()


if __name__ == "__main__":
    test_flow_message_counts_mock()
    test_flow_message_counts_stream()
    test_chained_weather_divide_mock()
