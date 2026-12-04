"""DeepSeek 对话服务测试。默认 mock 上游；加 --live 时在本地有 key 的情况下打真实请求。

在 student_system-master 根目录执行：python scripts/test_deepseek_chat.py
"""

import argparse
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.core.exceptions.errors import BusinessError
from app.ai.agents.chat_agent.schemas import DeepSeekChatMessage, DeepSeekChatRequest
from app.ai.llm.providers import deepseek as deepseek_module
from app.ai.llm.providers.deepseek import DeepSeekService, _KEY_FILE


def _expect_error(coro_fn, status_code, message):
    try:
        asyncio.run(coro_fn())
    except BusinessError as exc:
        assert exc.status_code == status_code, (exc.status_code, exc.message)
        assert exc.message == message, exc.message
        return
    raise AssertionError(f"期望业务错误：{status_code} {message}")


def test_empty_messages_rejected():
    service = DeepSeekService()

    async def run():
        await service.chat(DeepSeekChatRequest(messages=[]))

    _expect_error(run, 422, "消息不能为空")


def test_invalid_model_rejected():
    service = DeepSeekService()
    body = DeepSeekChatRequest(
        messages=[DeepSeekChatMessage(role="user", content="hi")],
        model="unknown-model",
    )

    async def run():
        await service.chat(body)

    _expect_error(run, 422, "不支持的模型")


def test_missing_key_rejected(monkeypatch_key: Path):
    deepseek_module._KEY_FILE = monkeypatch_key / "missing.key"
    service = DeepSeekService()
    body = DeepSeekChatRequest(messages=[DeepSeekChatMessage(role="user", content="hi")])

    async def run():
        await service.chat(body)

    _expect_error(run, 400, "DeepSeek 未配置")


def test_mock_upstream_success(key_dir: Path):
    key_file = key_dir / "deepseek.key"
    key_file.write_text("test-key", encoding="utf-8")
    deepseek_module._KEY_FILE = key_file

    fake_response = type(
        "Resp",
        (),
        {
            "ok": True,
            "json": lambda self: {
                "model": "deepseek-chat",
                "choices": [{"message": {"content": "你好"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5, "prompt_cache_hit_tokens": 1, "prompt_cache_miss_tokens": 2, "completion_tokens_details": {"reasoning_tokens": 1}},
            },
        },
    )()

    service = DeepSeekService()
    body = DeepSeekChatRequest(
        messages=[DeepSeekChatMessage(role="user", content="你好")],
        temperature=0.7,
        max_tokens=512,
    )
    captured = {}

    async def run():
        def fake_post(url, json, headers, timeout):
            captured["json"] = json
            return fake_response

        with patch("app.ai.llm.providers.deepseek.requests.post", side_effect=fake_post):
            return await service.chat(body)

    result = asyncio.run(run())
    assert result.content == "你好"
    assert result.usage.prompt_cache_hit_tokens == 1
    assert result.usage.completion_tokens_details["reasoning_tokens"] == 1
    assert captured["json"]["temperature"] == 0.7
    assert captured["json"]["max_tokens"] == 512


def test_mock_stream(key_dir: Path):
    key_file = key_dir / "deepseek.key"
    key_file.write_text("test-key", encoding="utf-8")
    deepseek_module._KEY_FILE = key_file

    fake_response = type(
        "Resp",
        (),
        {
            "ok": True,
            "json": lambda self: {
                "model": "deepseek-chat",
                "choices": [{"message": {"content": "你好"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        },
    )()

    service = DeepSeekService()
    body = DeepSeekChatRequest(messages=[DeepSeekChatMessage(role="user", content="你好")])

    async def run():
        with patch("app.ai.llm.providers.deepseek.requests.post", return_value=fake_response):
            chunks = [part async for part in service.iter_stream(body)]
        return chunks

    chunks = asyncio.run(run())
    assert any("delta" in part for part in chunks)
    assert any("[DONE]" in part for part in chunks)


def test_mock_tool_weather_loop(key_dir: Path):
    key_file = key_dir / "deepseek.key"
    key_file.write_text("test-key", encoding="utf-8")
    deepseek_module._KEY_FILE = key_file

    calls = {"n": 0}

    def fake_post(url, json, headers, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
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
                                    "function": {"name": "get_city_weather", "arguments": '{"city":"深圳"}'},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        else:
            body = {
                "model": "deepseek-chat",
                "choices": [
                    {
                        "message": {"content": "深圳当前多云，气温 28°C。"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
            }
        return type("Resp", (), {"ok": True, "json": lambda self: body})()

    service = DeepSeekService()
    body = DeepSeekChatRequest(messages=[DeepSeekChatMessage(role="user", content="深圳天气怎么样？")])

    async def run():
        with patch("app.ai.llm.providers.deepseek.requests.post", side_effect=fake_post):
            with patch(
                "app.ai.tools.registry.execute_get_city_weather",
                return_value={"city": "深圳", "temperature_c": 28.0, "weather_description": "多云"},
            ):
                return await service.chat(body)

    result = asyncio.run(run())
    assert "深圳" in result.content
    assert result.tool_call_flow is not None
    assert len(result.tool_call_flow) >= 3
    assert calls["n"] == 2
    req_step = result.tool_call_flow[0]
    assert req_step.phase == "upstream_request"
    assert req_step.detail["request_body"]["tools"]
    assert result.tool_call_flow[1].detail["response_body"]["choices"][0]["finish_reason"] == "tool_calls"


def test_config_lists_models():
    service = DeepSeekService()
    config = service.get_config()
    ids = {item.id for item in config.models}
    assert {"deepseek-chat", "deepseek-reasoner", "deepseek-flash", "deepseek-v4-pro"} <= ids
    assert len(config.params) >= 3
    assert config.chat_storage in {"localstorage", "mysql", "sqlite", "json"}


def test_live_call():
    if not _KEY_FILE.is_file() or not _KEY_FILE.read_text(encoding="utf-8").strip():
        print("跳过 live：未找到 key/deepseek.key")
        return
    service = DeepSeekService()
    body = DeepSeekChatRequest(messages=[DeepSeekChatMessage(role="user", content="用一句话介绍 FastAPI。")])
    result = asyncio.run(service.chat(body))
    assert result.content.strip()
    print("live ok:", result.content[:80])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="使用真实 DeepSeek API")
    args = parser.parse_args()

    test_empty_messages_rejected()
    test_invalid_model_rejected()
    test_config_lists_models()
    with tempfile.TemporaryDirectory() as tmp:
        key_dir = Path(tmp)
        test_missing_key_rejected(key_dir)
        test_mock_upstream_success(key_dir)
        test_mock_stream(key_dir)
        test_mock_tool_weather_loop(key_dir)
    deepseek_module._KEY_FILE = _KEY_FILE
    if args.live:
        test_live_call()
    print("test_deepseek_chat: ok")


class DeepSeekChatTests(unittest.TestCase):
    def test_empty_messages_rejected(self) -> None:
        test_empty_messages_rejected()

    def test_invalid_model_rejected(self) -> None:
        test_invalid_model_rejected()

    def test_config_lists_models(self) -> None:
        test_config_lists_models()

    def test_missing_key_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            test_missing_key_rejected(Path(tmp))

    def test_mock_upstream_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            test_mock_upstream_success(Path(tmp))

    def test_mock_stream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            test_mock_stream(Path(tmp))

    def test_mock_tool_weather_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            test_mock_tool_weather_loop(Path(tmp))

    def test_live_call(self) -> None:
        test_live_call()


if __name__ == "__main__":
    main()
