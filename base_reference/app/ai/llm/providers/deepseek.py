# 导入用途说明
# asyncio：把同步 requests 放到线程池。
# logging：记录模型、token、对话正文与 SSE JSON（app.llm → logs/llm/）。
# os：可选 API 地址与超时。
# pathlib.Path：定位 key/deepseek.key。
# requests：调用 DeepSeek OpenAI 兼容接口。
# core.errors.BusinessError：校验失败、未配置、上游失败。
# scheme.deepseek：入参与成功 data。

"""DeepSeek 对话转发。无数据库、无会话表。"""

import asyncio
import copy
import json
import logging
import os
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import requests

from app.core.exceptions.errors import BusinessError
from app.core.middleware.request_context import get_request_id, run_with_request_id
from app.ai.agents.chat_agent.schemas import (
    ALLOWED_DEEPSEEK_MODELS,
    DeepSeekChatMessage,
    DeepSeekChatRequest,
    DeepSeekChatResult,
    DeepSeekConfigData,
    DeepSeekModelOption,
    DeepSeekParamOption,
    DeepSeekTokenUsage,
    DeepSeekToolCallFlowStep,
)
from app.ai.tools.registry import DEEPSEEK_TOOLS, augment_system_messages, run_tool_call
from app.ai.memory.budget import model_budget, validate_upstream_budget
from app.core.config.paths import KEY_DIR, PROJECT_ROOT

llm_logger = logging.getLogger("app.llm")

_KEY_FILE = KEY_DIR / "deepseek.key"
_DEFAULT_BASE = "https://api.deepseek.com"
_DEFAULT_MODEL = "deepseek-chat"
_MAX_MESSAGES = 50
_MAX_CONTENT_CHARS = 16_000
_DEFAULT_TIMEOUT = 120.0
_MAX_TOOL_ROUNDS = 5

_MODEL_CATALOG: tuple[tuple[str, str, str], ...] = (
    ("deepseek-chat", "DeepSeek Chat", "通用对话"),
    ("deepseek-reasoner", "DeepSeek Reasoner", "深度思考"),
    ("deepseek-flash", "DeepSeek Flash", "快速响应"),
    ("deepseek-v4-pro", "DeepSeek V4 Pro", "复杂任务"),
)

_PARAM_CATALOG: tuple[tuple[str, str, float, float, float, float], ...] = (
    ("temperature", "温度", 0, 2, 0.1, 1.0),
    ("max_tokens", "最大输出 Token", 1, 393216, 1, 4096),
    ("top_p", "Top P", 0.000001, 1, 0.01, 1.0),
)


def _load_api_key() -> str:
    if not _KEY_FILE.is_file():
        raise BusinessError("DeepSeek 未配置", status_code=400)
    key = _KEY_FILE.read_text(encoding="utf-8").strip()
    if not key:
        raise BusinessError("DeepSeek 未配置", status_code=400)
    return key


def _resolve_model(model: str | None) -> str:
    selected = (model or _DEFAULT_MODEL).strip() or _DEFAULT_MODEL
    if selected not in ALLOWED_DEEPSEEK_MODELS:
        raise BusinessError("不支持的模型", status_code=422)
    return selected


def _validate_messages(messages: list[DeepSeekChatMessage], *, assembled: bool = False) -> None:
    if not messages:
        raise BusinessError("消息不能为空", status_code=422)
    if len(messages) > _MAX_MESSAGES + int(assembled):
        raise BusinessError("消息条数过多", status_code=422)
    for item in messages:
        if len(item.content) > _MAX_CONTENT_CHARS and not (assembled and item.role == "system"):
            raise BusinessError("单条消息过长", status_code=422)


def _api_settings() -> tuple[str, float]:
    base = os.getenv("DEEPSEEK_API_BASE", _DEFAULT_BASE).strip().rstrip("/")
    timeout_raw = os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "").strip()
    timeout = float(timeout_raw) if timeout_raw else _DEFAULT_TIMEOUT
    return base, timeout


def _generation_fields(body: DeepSeekChatRequest) -> dict:
    generation = body.model_dump(exclude={"messages", "model", "stream", "session_id", "system_prompt"}, exclude_none=True)
    generation.setdefault("max_tokens", model_budget(body.model).output_tokens)
    return generation


def _chat_payload(
    *,
    messages: list[DeepSeekChatMessage],
    model: str,
    stream: bool,
    generation: dict[str, float | int],
) -> dict:
    payload = {
        "model": model,
        "messages": [{"role": m.role, "content": m.content} for m in messages],
        "stream": stream,
    }
    payload.update(generation)
    return payload


def _auth_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def _messages_json(messages: list[DeepSeekChatMessage]) -> str:
    return json.dumps([{"role": m.role, "content": m.content} for m in messages], ensure_ascii=False)


def _log_request_messages(messages: list[DeepSeekChatMessage], *, stream: bool) -> None:
    # 对话可能包含敏感信息，默认不记录正文；仅显式启用时写入。
    if os.getenv("LLM_LOG_CONTENT", "false").lower() in ("1", "true", "yes"):
        llm_logger.info("deepseek request stream=%s messages=%s", stream, _messages_json(messages))


def _log_sse_json_line(line: str) -> None:
    """写入上游 SSE 原始 JSON（data: 后的 payload，不做字段裁剪）。"""
    if os.getenv("LLM_LOG_CONTENT", "false").lower() not in ("1", "true", "yes"):
        return
    stripped = line.strip()
    if not stripped.startswith("data:"):
        if stripped:
            llm_logger.info("deepseek sse line=%s", stripped)
        return
    payload = stripped[5:].strip()
    if payload == "[DONE]":
        llm_logger.info("deepseek sse [DONE]")
        return
    llm_logger.info("deepseek sse %s", payload)


def _log_upstream_json(*, stream: bool, body: dict) -> None:
    # 响应正文与请求正文遵循相同开关。
    if os.getenv("LLM_LOG_CONTENT", "false").lower() not in ("1", "true", "yes"):
        return
    llm_logger.info(
        "deepseek response stream=%s body=%s",
        stream,
        json.dumps(body, ensure_ascii=False),
    )


def _merge_usage(
    left: DeepSeekTokenUsage | None,
    right: DeepSeekTokenUsage | None,
) -> DeepSeekTokenUsage | None:
    if right is None:
        return left
    if left is None:
        return right
    return DeepSeekTokenUsage(
        prompt_tokens=left.prompt_tokens + right.prompt_tokens,
        completion_tokens=left.completion_tokens + right.completion_tokens,
        total_tokens=left.total_tokens + right.total_tokens,
        prompt_cache_hit_tokens=_sum_optional(left.prompt_cache_hit_tokens, right.prompt_cache_hit_tokens),
        prompt_cache_miss_tokens=_sum_optional(left.prompt_cache_miss_tokens, right.prompt_cache_miss_tokens),
        prompt_tokens_details=right.prompt_tokens_details or left.prompt_tokens_details,
        completion_tokens_details=right.completion_tokens_details or left.completion_tokens_details,
    )


def _sum_optional(a: int | None, b: int | None) -> int | None:
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


def _usage_from_raw(usage_raw: object) -> DeepSeekTokenUsage | None:
    if not isinstance(usage_raw, dict):
        return None
    try:
        return DeepSeekTokenUsage(
            prompt_tokens=int(usage_raw["prompt_tokens"]),
            completion_tokens=int(usage_raw["completion_tokens"]),
            total_tokens=int(usage_raw["total_tokens"]),
            prompt_cache_hit_tokens=usage_raw.get("prompt_cache_hit_tokens"),
            prompt_cache_miss_tokens=usage_raw.get("prompt_cache_miss_tokens"),
            prompt_tokens_details=usage_raw.get("prompt_tokens_details"),
            completion_tokens_details=usage_raw.get("completion_tokens_details"),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _merge_stream_sse_line(line: str, capture: "_StreamCapture") -> None:
    """从 SSE 行提取 model / usage / finish_reason（摘要用）。"""
    stripped = line.strip()
    if not stripped.startswith("data:"):
        return
    payload = stripped[5:].strip()
    if not payload or payload == "[DONE]":
        return
    try:
        body = json.loads(payload)
    except ValueError:
        return
    if isinstance(body.get("model"), str):
        capture.resolved_model = body["model"]
    usage = _usage_from_raw(body.get("usage"))
    if usage:
        capture.usage = usage
    choices = body.get("choices") or []
    if choices and isinstance(choices[0], dict):
        finish = choices[0].get("finish_reason")
        if isinstance(finish, str):
            capture.finish_reason = finish


@dataclass
class _StreamCapture:
    upstream_status: int = 0
    upstream_chunks: int = 0
    resolved_model: str | None = None
    usage: DeepSeekTokenUsage | None = None
    finish_reason: str | None = None
    transport_error: bool = False


def _log_stream_end(*, model: str, capture: _StreamCapture, sent_to_client: bool, stream_error: bool) -> None:
    resolved = capture.resolved_model or model
    if capture.transport_error or capture.upstream_status >= 400 or stream_error:
        llm_logger.warning(
            "deepseek chat end model=%s stream=true upstream_status=%s upstream_chunks=%s "
            "sent_to_client=%s outcome=error",
            resolved,
            capture.upstream_status or "—",
            capture.upstream_chunks,
            sent_to_client,
        )
        return
    if capture.usage:
        llm_logger.info(
            "deepseek chat end model=%s stream=true upstream_status=%s upstream_chunks=%s "
            "finish_reason=%s prompt_tokens=%s completion_tokens=%s outcome=ok",
            resolved,
            capture.upstream_status,
            capture.upstream_chunks,
            capture.finish_reason or "—",
            capture.usage.prompt_tokens,
            capture.usage.completion_tokens,
        )
        return
    llm_logger.info(
        "deepseek chat end model=%s stream=true upstream_status=%s upstream_chunks=%s "
        "finish_reason=%s outcome=ok",
        resolved,
        capture.upstream_status,
        capture.upstream_chunks,
        capture.finish_reason or "—",
    )


def _build_upstream_payload(
    *,
    api_messages: list[dict],
    model: str,
    generation: dict[str, float | int],
    stream: bool,
) -> dict:
    payload: dict = {
        "model": model,
        "messages": copy.deepcopy(api_messages),
        "stream": stream,
        "tools": DEEPSEEK_TOOLS,
        "tool_choice": "auto",
    }
    payload.update(generation)
    return payload


def _upstream_request_detail(*, url: str, payload: dict) -> dict:
    return {
        "endpoint": url,
        "request_headers": {
            "Authorization": "Bearer ***（已脱敏）",
            "Content-Type": "application/json",
        },
        "request_body": copy.deepcopy(payload),
    }


def _post_chat_completions_raw(
    *,
    url: str,
    timeout: float,
    payload: dict,
    api_key: str,
) -> dict:
    """发送当前轮已记录的请求体，避免展示数据与实际请求分开构造。"""
    headers = _auth_headers(api_key)
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        llm_logger.warning("deepseek upstream request error: %s", exc)
        raise BusinessError("DeepSeek 网络连接失败，请检查网络或代理后重试", status_code=502) from None
    if not response.ok:
        snippet = (response.text or "")[:500]
        llm_logger.warning("deepseek upstream status=%s body=%s", response.status_code, snippet)
        raise BusinessError("DeepSeek 请求失败", status_code=502)
    try:
        body = response.json()
    except ValueError:
        raise BusinessError("DeepSeek 请求失败", status_code=502) from None
    if not isinstance(body, dict):
        raise BusinessError("DeepSeek 请求失败", status_code=502)
    return body


def _result_from_upstream_body(body: dict, *, model: str, tool_call_flow: list[DeepSeekToolCallFlowStep] | None) -> DeepSeekChatResult:
    _log_upstream_json(stream=False, body=body)
    choices = body.get("choices") or []
    if not choices:
        raise BusinessError("DeepSeek 请求失败", status_code=502)
    message = choices[0].get("message") or {}
    content = message.get("content")
    if not isinstance(content, str):
        raise BusinessError("DeepSeek 请求失败", status_code=502)
    usage = _usage_from_raw(body.get("usage"))
    finish = choices[0].get("finish_reason")
    finish_reason = finish if isinstance(finish, str) else None
    resolved_model = body.get("model") if isinstance(body.get("model"), str) else model
    if usage:
        llm_logger.info(
            "deepseek chat model=%s stream=false prompt_tokens=%s completion_tokens=%s",
            resolved_model,
            usage.prompt_tokens,
            usage.completion_tokens,
        )
    else:
        llm_logger.info("deepseek chat model=%s stream=false", resolved_model)
    flow_out = tool_call_flow if tool_call_flow else None
    return DeepSeekChatResult(
        model=resolved_model,
        content=content,
        finish_reason=finish_reason,
        usage=usage,
        reasoning_content=message.get("reasoning_content") if isinstance(message.get("reasoning_content"), str) else None,
        logprobs=choices[0].get("logprobs") if isinstance(choices[0].get("logprobs"), dict) else None,
        tool_call_flow=flow_out,
    )


def _call_deepseek_sync(
    *,
    messages: list[DeepSeekChatMessage],
    model: str,
    api_key: str,
    generation: dict[str, float | int],
) -> DeepSeekChatResult:
    return _chat_with_tools_sync(messages=messages, model=model, api_key=api_key, generation=generation)


def _chat_with_tools_sync(
    *,
    messages: list[DeepSeekChatMessage],
    model: str,
    api_key: str,
    generation: dict[str, float | int],
) -> DeepSeekChatResult:
    api_messages = augment_system_messages(
        [{"role": m.role, "content": m.content} for m in messages],
    )
    flow: list[DeepSeekToolCallFlowStep] = []
    step_index = 0
    total_usage: DeepSeekTokenUsage | None = None
    resolved_model = model
    used_tool = False

    base, timeout = _api_settings()
    upstream_url = f"{base}/chat/completions"

    for round_i in range(_MAX_TOOL_ROUNDS):
        round_payload = _build_upstream_payload(
            api_messages=api_messages,
            model=model,
            generation=generation,
            stream=False,
        )
        validate_upstream_budget(api_messages, model=model, output_tokens=generation.get("max_tokens"), tools=DEEPSEEK_TOOLS)
        req_desc = (
            "后端把当前 messages、tools、tool_choice 与生成参数组装为 OpenAI 兼容 JSON，"
            "POST 到 DeepSeek /chat/completions。"
        )
        if round_i == 0:
            req_desc += "本轮为首次请求，messages 通常仅含 system 与 user。"
        else:
            req_desc += "messages 已包含上一轮 assistant(tool_calls) 与 role=tool 结果。"
        flow.append(
            DeepSeekToolCallFlowStep(
                index=step_index,
                phase="upstream_request",
                title=f"第 {round_i + 1} 轮 · 请求 DeepSeek",
                description=req_desc,
                detail=_upstream_request_detail(url=upstream_url, payload=round_payload),
            ),
        )
        step_index += 1

        body = _post_chat_completions_raw(
            url=upstream_url,
            timeout=timeout,
            payload=round_payload,
            api_key=api_key,
        )
        _log_upstream_json(stream=False, body=body)
        choices = body.get("choices") or []
        if not choices:
            raise BusinessError("DeepSeek 请求失败", status_code=502)
        message = choices[0].get("message") or {}
        finish = choices[0].get("finish_reason")
        finish_reason = finish if isinstance(finish, str) else None
        round_usage = _usage_from_raw(body.get("usage"))
        total_usage = _merge_usage(total_usage, round_usage)
        if isinstance(body.get("model"), str):
            resolved_model = body["model"]

        tool_calls = message.get("tool_calls")

        flow.append(
            DeepSeekToolCallFlowStep(
                index=step_index,
                phase="upstream_response",
                title=f"第 {round_i + 1} 轮 · DeepSeek 响应",
                description=(
                    "DeepSeek 返回的完整 JSON。finish_reason=tool_calls 表示模型要求调用工具；"
                    "stop 表示可直接使用 choices[0].message.content 作为最终回复。"
                ),
                detail={"response_body": body},
            ),
        )
        step_index += 1

        if finish_reason != "tool_calls" or not isinstance(tool_calls, list) or not tool_calls:
            result = _result_from_upstream_body(body, model=resolved_model, tool_call_flow=flow if used_tool else None)
            result.usage = total_usage
            return result

        assistant_msg: dict = {"role": "assistant", "content": message.get("content")}
        if assistant_msg["content"] is None:
            assistant_msg["content"] = ""
        assistant_msg["tool_calls"] = tool_calls
        api_messages.append(assistant_msg)

        for item in tool_calls:
            if not isinstance(item, dict):
                continue
            fn = item.get("function") if isinstance(item.get("function"), dict) else {}
            name = fn.get("name") if isinstance(fn.get("name"), str) else ""
            arguments = fn.get("arguments") if isinstance(fn.get("arguments"), str) else "{}"
            tool_id = item.get("id") if isinstance(item.get("id"), str) else ""
            arguments_parsed: object
            try:
                arguments_parsed = json.loads(arguments) if arguments else {}
            except ValueError:
                arguments_parsed = {"_parse_error": "arguments 不是合法 JSON", "raw": arguments}
            tool_result = run_tool_call(name, arguments)
            used_tool = True
            tool_message = {
                "role": "tool",
                "tool_call_id": tool_id,
                "content": json.dumps(tool_result, ensure_ascii=False),
            }
            flow.append(
                DeepSeekToolCallFlowStep(
                    index=step_index,
                    phase="tool_execution",
                    title=f"执行工具 · {name or 'unknown'}",
                    description=(
                        "后端根据 tool_calls 解析 function.name 与 function.arguments，"
                        "调用已注册工具（如 get_city_weather、divide_number），"
                        "将结果写入 role=tool 消息并追加到 messages，供下一轮 DeepSeek 请求使用。"
                    ),
                    detail={
                        "tool_call_from_model": item,
                        "function_name": name,
                        "tool_call_id": tool_id,
                        "arguments_raw": arguments,
                        "arguments_parsed": arguments_parsed,
                        "handler": "service.deepseek_tools.run_tool_call",
                        "tool_result": tool_result,
                        "tool_message_appended": tool_message,
                    },
                ),
            )
            step_index += 1
            api_messages.append(tool_message)

    raise BusinessError("工具调用轮次过多", status_code=502)


def _stream_deepseek_in_thread(
    *,
    loop: asyncio.AbstractEventLoop,
    queue: asyncio.Queue[tuple[str, str | BusinessError | None]],
    capture: _StreamCapture,
    messages: list[DeepSeekChatMessage],
    model: str,
    api_key: str,
    generation: dict[str, float | int],
) -> None:
    base, timeout = _api_settings()
    url = f"{base}/chat/completions"
    payload = _chat_payload(messages=messages, model=model, stream=True, generation=generation)
    headers = _auth_headers(api_key)

    def put(item: tuple[str, str | BusinessError | None]) -> None:
        asyncio.run_coroutine_threadsafe(queue.put(item), loop).result()

    try:
        with requests.post(
            url,
            json=payload,
            headers=headers,
            stream=True,
            timeout=(10.0, timeout),
        ) as response:
            capture.upstream_status = response.status_code
            if not response.ok:
                llm_logger.warning("deepseek upstream error status=%s", response.status_code)
                put(("error", BusinessError("DeepSeek 请求失败", status_code=502)))
                return
            for line in response.iter_lines(decode_unicode=True):
                if not line:
                    continue
                capture.upstream_chunks += 1
                _log_sse_json_line(line)
                _merge_stream_sse_line(line, capture)
                put(("chunk", f"{line}\n\n"))
    except requests.RequestException:
        capture.transport_error = True
        put(("error", BusinessError("DeepSeek 请求失败", status_code=502)))
    finally:
        put(("end", None))


class DeepSeekService:
    """读取 key 并转发对话。"""

    def get_config(self) -> DeepSeekConfigData:
        models = [
            DeepSeekModelOption(id=item[0], label=item[1], description=item[2])
            for item in _MODEL_CATALOG
        ]
        params = [
            DeepSeekParamOption(
                key=item[0],
                label=item[1],
                min=item[2],
                max=item[3],
                step=item[4],
                default=item[5],
            )
            for item in _PARAM_CATALOG
        ]
        from app.ai.memory.short_term.persistence.config import resolve_chat_storage
        from app.ai.memory.memory_service import MemoryService

        ext = MemoryService.config_extensions()
        return DeepSeekConfigData(
            models=models,
            params=params,
            default_model=_DEFAULT_MODEL,
            chat_storage=resolve_chat_storage(),  # type: ignore[arg-type]
            memory_available=ext["memory_available"],
            memory_unavailable_reason=ext["memory_unavailable_reason"],
            memory_context_modes=ext["memory_context_modes"],
            memory_default_settings=ext["memory_default_settings"],
        )

    async def chat(
        self, body: DeepSeekChatRequest, *, memory_metadata: dict | None = None
    ) -> DeepSeekChatResult:
        _validate_messages(body.messages, assembled=memory_metadata is not None)
        selected = _resolve_model(body.model)
        api_key = _load_api_key()
        generation = _generation_fields(body)
        request_id = get_request_id()
        llm_logger.info("deepseek chat start model=%s stream=false", selected)
        _log_request_messages(body.messages, stream=False)
        result = await asyncio.to_thread(
            lambda: run_with_request_id(
                request_id,
                lambda: _call_deepseek_sync(
                    messages=body.messages,
                    model=selected,
                    api_key=api_key,
                    generation=generation,
                ),
            ),
        )
        if memory_metadata is not None:
            result = result.model_copy(update={"memory_metadata": memory_metadata})
        return result

    async def iter_stream(
        self, body: DeepSeekChatRequest, *, memory_metadata: dict | None = None, on_complete=None
    ) -> AsyncIterator[str]:
        """完成工具循环后，将最终回复以 OpenAI 兼容 SSE 推送给前端。"""
        _validate_messages(body.messages, assembled=memory_metadata is not None)
        selected = _resolve_model(body.model)
        api_key = _load_api_key()
        generation = _generation_fields(body)
        request_id = get_request_id()
        llm_logger.info("deepseek chat start model=%s stream=true (tool-aware)", selected)
        _log_request_messages(body.messages, stream=True)
        try:
            result = await asyncio.to_thread(
                lambda: run_with_request_id(
                    request_id,
                    lambda: _chat_with_tools_sync(
                        messages=body.messages,
                        model=selected,
                        api_key=api_key,
                        generation=generation,
                    ),
                ),
            )
        except BusinessError as exc:
            llm_logger.warning("deepseek chat stream aborted: %s", exc.message)
            err_chunk = json.dumps({"error": {"message": exc.message}}, ensure_ascii=False)
            yield f"data: {err_chunk}\n\n"
            yield "data: [DONE]\n\n"
            return
        except Exception:
            llm_logger.exception("deepseek chat stream unexpected error")
            err_chunk = json.dumps({"error": {"message": "DeepSeek 请求失败"}}, ensure_ascii=False)
            yield f"data: {err_chunk}\n\n"
            yield "data: [DONE]\n\n"
            return
        if on_complete is not None:
            try:
                await on_complete(result)
            except Exception:
                if memory_metadata is not None:
                    memory_metadata.setdefault("memory_warnings", []).append("本轮记忆更新失败")
        sent = False
        if result.reasoning_content:
            chunk = json.dumps(
                {"choices": [{"delta": {"reasoning_content": result.reasoning_content}}]},
                ensure_ascii=False,
            )
            yield f"data: {chunk}\n\n"
            sent = True
        if result.content:
            chunk = json.dumps(
                {"choices": [{"delta": {"content": result.content}}]},
                ensure_ascii=False,
            )
            yield f"data: {chunk}\n\n"
            sent = True
        meta: dict = {
            "model": result.model,
            "choices": [{"finish_reason": result.finish_reason, "index": 0}],
        }
        if result.usage:
            meta["usage"] = result.usage.model_dump()
        if result.tool_call_flow:
            meta["tool_call_flow"] = [step.model_dump() for step in result.tool_call_flow]
        if memory_metadata is not None:
            meta["memory_metadata"] = memory_metadata
        yield f"data: {json.dumps(meta, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"
        capture = _StreamCapture(upstream_status=200, upstream_chunks=2 if sent else 1)
        capture.resolved_model = result.model
        capture.usage = result.usage
        capture.finish_reason = result.finish_reason
        _log_stream_end(model=selected, capture=capture, sent_to_client=sent, stream_error=False)


def deepseek_service() -> DeepSeekService:
    """同步工厂，与 file_service 相同，不绑定数据库会话。"""
    return DeepSeekService()
