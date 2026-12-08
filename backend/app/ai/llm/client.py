"""LLM 客户端（架构 4.9、4.10，FR-806，OQ-39）。

- 2026-12-08 起只有一个模型：百炼千问 qwen-plus（开发者定，不用 DeepSeek），传输层是 langchain_openai.ChatOpenAI
  （max_retries=0，SDK 自己不重试，重试由本模块控制）。此前是主 DeepSeek 备千问的双模型主备，主备编排保留。
- 超时、连接错误、429、5xx：按 LLM_RETRY_DELAYS（1、2、4 秒）重试，仍失败抛 LLMUnavailableError
  （业务码 1001，HTTP 200）。鉴权失败、参数错误不重试，直接换下一个模型（若配置多个 provider）。
- 没配 API Key 的模型直接跳过，不重试、不睡眠；都没配时同样抛 1001，不在导入时崩溃。
- 送出前用每个请求一个的 PlaceholderMasker 把证件号、手机号、银行卡、客户姓名换成占位符，
  收到后还原；流式输出里被分块拆开的占位符也能还原。
- 传输层（LLMTransport）和 sleep 都可注入，测试里用假的实现，不联网、不等待。

重试和主备切换在 LLMClient 里显式编排，没有用 Runnable.with_retry / with_fallbacks，原因：
1. 退避间隔要严格是配置里的 1、2、4 秒，并且 sleep 可替换（测试不真等）；with_retry 用 tenacity 的指数退避，
   间隔和抖动不好精确对齐，也不能注入 sleep。
2. 只有"可重试"的错误才重试，鉴权失败、没配 Key 要立刻换备用；流式输出一旦开始就不能换模型重来，
   要直接报 1001；这些规则 with_fallbacks 表达不了。
3. 调用方要知道这次是否用了备用模型（used_backup，Agent 据此在 degraded 里记 llm_backup）。

两种用法：

1. 直接调用（现有 Agent 都这样用，接口不变）：

       llm = get_llm_client()
       res = await llm.chat(messages, masker=ctx.masker)              # LLMResult
       data, res = await llm.chat_json(messages, masker=ctx.masker)   # json_mode
       res = await llm.chat(messages, tools=[...])                    # Function Calling，res.tool_calls
       async for piece in llm.stream_chat(messages, masker=ctx.masker): ...   # LLMStream

   messages 是 OpenAI 格式的字典列表。

2. 当作 LangChain Runnable（给 LCEL、LangGraph 用）：

       model = get_llm_client().chat_model(masker=ctx.masker)        # FailoverChatModel（BaseChatModel）
       chain = prompt | model | StrOutputParser()
       text = await chain.ainvoke({...})
       ai = await model.bind_tools([my_tool]).ainvoke(messages)       # ai.tool_calls
       json_model = model.bind(response_format={"type": "json_object"})   # 或 chat_model(json_mode=True)
       async for chunk in model.astream(messages): ...                # AIMessageChunk

   每次调用内部都走 LLMClient.chat / stream_chat，所以主备切换、1/2/4 秒重试、占位符脱敏与还原、1001 都一样；
   返回的 AIMessage.response_metadata 带 model_name 和 used_backup。只支持异步调用（ainvoke、astream）。
   绑定了工具或 JSON 模式时，astream 会退化为一次非流式调用、产出一个分块（工具调用不做逐块流式）。

   本模块只负责"让模型选工具、填参数"，不执行工具。ai.tool_calls 里的参数不能原样交给工具：
   执行一律经 app/ai/tools/langchain_adapter.py，用 bound_params 固定服务端参数（如 rag_search 的
   access_scopes 按角色注入）、用 before_call 对 LLM 选出的客户或对象标识（如 customer_id）过
   policy.authorize（规则详见 app/ai/workflows/base_graph.py 的模块说明）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, convert_to_openai_messages
from langchain_core.messages.tool import invalid_tool_call, tool_call, tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ConfigDict

from app.ai.tracing import trace_span
from app.core.config import get_settings
from app.core.exceptions import BizCode, BusinessError
from app.core.mask import PlaceholderMasker

logger = logging.getLogger("app.llm")

LLM_FAILED_MESSAGE = "LLM 服务暂时不可用，请稍后重试"


class LLMUnavailableError(BusinessError):
    """主备模型都失败（业务码 1001）。"""

    def __init__(self, message: str = LLM_FAILED_MESSAGE, *, data: Any = None) -> None:
        super().__init__(BizCode.LLM_FAILED, message, data=data)


class LLMTransientError(Exception):
    """可重试：超时、连接错误、429、5xx。"""


class LLMPermanentError(Exception):
    """不可重试：鉴权失败、参数错误、没配 Key。直接换下一个模型。"""


@dataclass
class LLMResult:
    content: str
    model: str = ""
    used_backup: bool = False
    tool_calls: list[dict[str, Any]] = field(default_factory=list)  # [{"id", "name", "arguments"（JSON 字符串）}]
    usage: dict[str, int] = field(default_factory=dict)


class LLMTransport(Protocol):
    """一个模型服务的传输层。tool_choice 只在调用方指定时才作为关键字参数传入。"""

    async def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float,
        request_timeout: float,
        json_mode: bool = False,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResult: ...

    def stream(
        self, *, model: str, messages: list[dict[str, Any]], temperature: float, request_timeout: float
    ) -> AsyncIterator[str]: ...


@dataclass(frozen=True)
class Provider:
    name: str
    model: str
    transport: LLMTransport
    max_attempts: int | None = None  # None：主模型 1 + len(retry_delays) 次，备用 1 次


# ---------------------------------------------------------------------------
# 传输层：langchain_openai.ChatOpenAI
# ---------------------------------------------------------------------------
def _classify(exc: BaseException) -> Exception:
    """把 ChatOpenAI / openai SDK 的异常归类为可重试或不可重试。"""
    import openai
    from langchain_core.exceptions import (
        ModelAPIError,
        ModelConnectionError,
        ModelRateLimitError,
        ModelTimeoutError,
    )

    if isinstance(exc, openai.APITimeoutError | openai.APIConnectionError | TimeoutError):
        return LLMTransientError(type(exc).__name__)
    if isinstance(exc, openai.APIStatusError):
        if exc.status_code == 429 or exc.status_code >= 500:
            return LLMTransientError(f"HTTP {exc.status_code}")
        return LLMPermanentError(f"HTTP {exc.status_code}")
    if isinstance(exc, ModelRateLimitError | ModelAPIError | ModelConnectionError | ModelTimeoutError):
        return LLMTransientError(type(exc).__name__)  # 如流式中途服务端报错（OpenAIStreamServerError）
    return LLMPermanentError(type(exc).__name__)


class ChatOpenAITransport:
    """langchain_openai.ChatOpenAI 的薄封装：每个模型名一个 ChatOpenAI 实例（max_retries=0），异常归类后重抛。

    - tools 走 bind_tools，json_mode 走 response_format={"type": "json_object"}，流式走 astream。
    - http_async_client 只给测试用（httpx.MockTransport），不联网也能走完 ChatOpenAI → openai SDK → HTTP 全链路。
    """

    def __init__(
        self, api_key: str, base_url: str, provider_name: str, *, http_async_client: Any | None = None
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._name = provider_name
        self._http_async_client = http_async_client
        self._models: dict[str, Any] = {}

    def chat_openai(self, model: str) -> Any:
        """该模型的 ChatOpenAI 实例（首次使用时创建）。没配 Key 抛 LLMPermanentError。"""
        if not self._api_key:
            raise LLMPermanentError(f"{self._name} 的 API Key 未配置")
        if model not in self._models:
            from langchain_openai import ChatOpenAI

            kwargs: dict[str, Any] = {
                "model": model,
                "api_key": self._api_key,
                "base_url": self._base_url,
                "max_retries": 0,  # 重试由 LLMClient 按 1、2、4 秒控制
            }
            if self._http_async_client is not None:
                kwargs["http_async_client"] = self._http_async_client
            self._models[model] = ChatOpenAI(**kwargs)
        return self._models[model]

    async def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float,
        request_timeout: float,
        json_mode: bool = False,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
    ) -> LLMResult:
        runnable = self.chat_openai(model)
        if tools:
            runnable = runnable.bind_tools(tools, tool_choice=tool_choice)
        kwargs: dict[str, Any] = {"temperature": temperature, "timeout": request_timeout}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            msg = await runnable.bind(**kwargs).ainvoke(messages)
        except Exception as exc:  # noqa: BLE001 - 统一归类后重抛
            raise _classify(exc) from exc
        tool_calls = [
            {"id": tc.get("id"), "name": tc["name"], "arguments": json.dumps(tc.get("args") or {}, ensure_ascii=False)}
            for tc in msg.tool_calls
        ]
        tool_calls += [
            {"id": tc.get("id"), "name": tc.get("name") or "", "arguments": tc.get("args") or ""}
            for tc in msg.invalid_tool_calls
        ]
        usage: dict[str, int] = {}
        if msg.usage_metadata:
            usage = {
                "prompt_tokens": msg.usage_metadata.get("input_tokens", 0),
                "completion_tokens": msg.usage_metadata.get("output_tokens", 0),
            }
        return LLMResult(content=_text_of(msg), model=model, tool_calls=tool_calls, usage=usage)

    async def stream(
        self, *, model: str, messages: list[dict[str, Any]], temperature: float, request_timeout: float
    ) -> AsyncIterator[str]:
        runnable = self.chat_openai(model).bind(temperature=temperature, timeout=request_timeout)
        try:
            async for chunk in runnable.astream(messages):
                text = _text_of(chunk)
                if text:
                    yield text
        except Exception as exc:  # noqa: BLE001
            raise _classify(exc) from exc


def _text_of(msg: BaseMessage) -> str:
    content = msg.content
    if isinstance(content, str):
        return content
    return msg.text


# ---------------------------------------------------------------------------
# 占位符还原（流式）
# ---------------------------------------------------------------------------
_MAX_PLACEHOLDER_LEN = 32
_PARTIAL_PLACEHOLDER_RE = re.compile(r"<[A-Z]{0,5}(?:_\d*)?(?: ?尾?号?\d{0,4})?$")


class _StreamRestorer:
    """流式还原：占位符可能被拆在两个分块之间，把可能是半截占位符的尾巴留到下一块。"""

    def __init__(self, masker: PlaceholderMasker) -> None:
        self._masker = masker
        self._buf = ""

    def feed(self, text: str) -> str:
        self._buf += text
        cut = len(self._buf)
        idx = self._buf.rfind("<")
        if (
            idx != -1
            and len(self._buf) - idx <= _MAX_PLACEHOLDER_LEN
            and _PARTIAL_PLACEHOLDER_RE.match(self._buf[idx:])
        ):
            cut = idx
        out, self._buf = self._buf[:cut], self._buf[cut:]
        return self._masker.restore(out)

    def flush(self) -> str:
        out, self._buf = self._buf, ""
        return self._masker.restore(out)


class LLMStream:
    """流式结果：async for 逐块取已还原的文本；结束后可读 model、used_backup。"""

    def __init__(self, agen: AsyncIterator[str], state: dict[str, Any]) -> None:
        self._agen = agen
        self._state = state

    def __aiter__(self) -> AsyncIterator[str]:
        return self._agen

    @property
    def model(self) -> str:
        return self._state.get("model", "")

    @property
    def used_backup(self) -> bool:
        return bool(self._state.get("used_backup"))


SleepFn = Callable[[float], Awaitable[None]]


class LLMClient:
    def __init__(
        self,
        providers: Sequence[Provider],
        *,
        retry_delays: Sequence[float] = (1.0, 2.0, 4.0),
        temperature: float = 0.1,
        timeout: float = 20.0,
        sleep: SleepFn = asyncio.sleep,
    ) -> None:
        self._providers = list(providers)
        self._delays = tuple(retry_delays)
        self._temperature = temperature
        self._timeout = timeout
        self._sleep = sleep

    @staticmethod
    def _mask_messages(
        messages: Sequence[dict[str, Any]], masker: PlaceholderMasker, names: Sequence[str]
    ) -> list[dict[str, Any]]:
        """正文和助手消息里的工具调用参数都换成占位符（多轮工具调用时，上一轮还原过的参数会再送回模型）。"""
        out = []
        for m in messages:
            m2 = dict(m)
            if isinstance(m2.get("content"), str):
                m2["content"] = masker.mask(m2["content"], list(names))
            if m2.get("tool_calls"):
                calls = []
                for tc in m2["tool_calls"]:
                    fn = tc.get("function") if isinstance(tc, dict) else None
                    if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                        tc = {**tc, "function": {**fn, "arguments": masker.mask(fn["arguments"], list(names))}}
                    calls.append(tc)
                m2["tool_calls"] = calls
            out.append(m2)
        return out

    def _attempts(self, index: int, provider: Provider) -> int:
        if provider.max_attempts is not None:
            return provider.max_attempts
        return 1 + len(self._delays) if index == 0 else 1

    async def _backoff(self, attempt: int, total: int) -> None:
        """第 attempt 次（从 0 起）失败后、还有下一次时，按 LLM_RETRY_DELAYS 等待。"""
        if attempt + 1 < total and attempt < len(self._delays):
            await self._sleep(self._delays[attempt])

    # -- 非流式 -------------------------------------------------------------
    async def chat(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        masker: PlaceholderMasker | None = None,
        customer_names: Sequence[str] = (),
        json_mode: bool = False,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        tool_choice: Any = None,
    ) -> LLMResult:
        masker = masker or PlaceholderMasker()
        masked = self._mask_messages(messages, masker, customer_names)
        temp = self._temperature if temperature is None else temperature
        extra: dict[str, Any] = {"tool_choice": tool_choice} if tools and tool_choice is not None else {}
        last: Exception | None = None
        # 链路 attrs：只记参数与用量，不记消息原文和系统提示词（OQ-42）
        base_attrs = {
            "temperature": temp, "timeout_seconds": self._timeout,
            "json_mode": json_mode, "tool_count": len(tools or []), "message_count": len(masked),
        }
        for idx, prov in enumerate(self._providers):
            total = self._attempts(idx, prov)
            for attempt in range(total):
                try:
                    with trace_span("LLM 调用", "llm", {
                        "model": prov.model, "role": "backup" if idx else "primary", "attempt": attempt + 1,
                        **base_attrs,
                    }) as span_attrs:
                        async with asyncio.timeout(self._timeout + 1):
                            res = await prov.transport.chat(
                                model=prov.model,
                                messages=masked,
                                temperature=temp,
                                request_timeout=self._timeout,
                                json_mode=json_mode,
                                tools=tools,
                                **extra,
                            )
                        if res.usage:
                            span_attrs.update(res.usage)
                        span_attrs["reply_chars"] = len(res.content or "")
                        if res.tool_calls:
                            span_attrs["tool_calls"] = [tc.get("name") or "" for tc in res.tool_calls]
                except LLMPermanentError as exc:
                    logger.warning("LLM %s 不可用（不重试）: %s", prov.name, exc)
                    last = exc
                    break
                except (LLMTransientError, TimeoutError) as exc:
                    logger.warning("LLM %s 第 %d 次调用失败: %s", prov.name, attempt + 1, type(exc).__name__)
                    last = exc
                    await self._backoff(attempt, total)
                    continue
                res.model = res.model or prov.model
                res.used_backup = idx > 0
                res.content = masker.restore(res.content)
                for tc in res.tool_calls:
                    if isinstance(tc.get("arguments"), str):
                        tc["arguments"] = masker.restore(tc["arguments"])
                return res
        raise LLMUnavailableError() from last

    async def chat_json(self, messages: Sequence[dict[str, Any]], **kw: Any) -> tuple[dict[str, Any], LLMResult]:
        """要求 JSON 输出并解析。解析不出对象时抛 ValueError，由调用方决定降级方式。"""
        res = await self.chat(messages, json_mode=True, **kw)
        text = res.content.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("LLM 返回的不是 JSON 对象")
        return data, res

    # -- 流式 ---------------------------------------------------------------
    def stream_chat(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        masker: PlaceholderMasker | None = None,
        customer_names: Sequence[str] = (),
        temperature: float | None = None,
    ) -> LLMStream:
        masker = masker or PlaceholderMasker()
        masked = self._mask_messages(messages, masker, customer_names)
        temp = self._temperature if temperature is None else temperature
        state: dict[str, Any] = {}

        async def _gen() -> AsyncIterator[str]:
            last: Exception | None = None
            base_attrs = {
                "temperature": temp, "timeout_seconds": self._timeout, "stream": True,
                "message_count": len(masked),
            }
            for idx, prov in enumerate(self._providers):
                total = self._attempts(idx, prov)
                for attempt in range(total):
                    restorer = _StreamRestorer(masker)
                    started = False
                    streamed_chars = 0
                    chunks = 0
                    try:
                        with trace_span("LLM 调用", "llm", {
                            "model": prov.model, "role": "backup" if idx else "primary", "attempt": attempt + 1,
                            **base_attrs,
                        }) as span_attrs:
                            async for piece in prov.transport.stream(
                                model=prov.model, messages=masked, temperature=temp, request_timeout=self._timeout
                            ):
                                started = True
                                out = restorer.feed(piece)
                                if out:
                                    streamed_chars += len(out)
                                    chunks += 1
                                    yield out
                            tail = restorer.flush()
                            if tail:
                                streamed_chars += len(tail)
                                chunks += 1
                                yield tail
                            span_attrs["reply_chars"] = streamed_chars
                            span_attrs["chunks"] = chunks
                        state.update(model=prov.model, used_backup=idx > 0)
                        return
                    except LLMPermanentError as exc:
                        last = exc
                        if started:
                            raise LLMUnavailableError() from exc
                        break
                    except (LLMTransientError, TimeoutError) as exc:
                        last = exc
                        if started:  # 已经输出了内容，不能换模型重来
                            raise LLMUnavailableError() from exc
                        await self._backoff(attempt, total)
            raise LLMUnavailableError() from last

        return LLMStream(_gen(), state)

    # -- LangChain Runnable ---------------------------------------------------
    def chat_model(
        self,
        *,
        masker: PlaceholderMasker | None = None,
        customer_names: Sequence[str] = (),
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> FailoverChatModel:
        """返回可放进 LCEL、LangGraph 的 BaseChatModel，内部仍走本客户端的主备切换、重试和占位符脱敏。

        masker 传 AgentContext.masker 时，同一请求里多次调用共用一套占位符编号；不传则每次调用一个新的。
        """
        return FailoverChatModel(
            client=self,
            masker=masker,
            customer_names=tuple(customer_names),
            temperature=temperature,
            json_mode=json_mode,
        )


# ---------------------------------------------------------------------------
# LangChain 适配：BaseChatModel → LLMClient
# ---------------------------------------------------------------------------
class FailoverChatModel(BaseChatModel):
    """把 LLMClient 包成 LangChain 聊天模型。由 LLMClient.chat_model() 创建，不要直接实例化。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    client: Any  # LLMClient
    masker: Any = None  # PlaceholderMasker | None
    customer_names: tuple[str, ...] = ()
    temperature: float | None = None
    json_mode: bool = False

    @property
    def _llm_type(self) -> str:
        return "wealth-failover-chat"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"temperature": self.temperature, "json_mode": self.json_mode}

    def bind_tools(self, tools: Sequence[Any], *, tool_choice: Any = None, **kwargs: Any) -> Any:
        """工具转成 OpenAI 格式后绑定；tool_choice 原样交给 ChatOpenAI.bind_tools 处理（"auto"、"any"、工具名等）。"""
        formatted = [convert_to_openai_tool(t) for t in tools]
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        return self.bind(tools=formatted, **kwargs)

    def _masker(self) -> PlaceholderMasker:
        return self.masker if self.masker is not None else PlaceholderMasker()

    def _wants_json(self, kwargs: dict[str, Any]) -> bool:
        fmt = kwargs.get("response_format")
        return self.json_mode or (isinstance(fmt, dict) and fmt.get("type") == "json_object")

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise NotImplementedError("FailoverChatModel 只支持异步调用（ainvoke、astream）")

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        res = await self.client.chat(
            convert_to_openai_messages(messages),
            masker=self._masker(),
            customer_names=self.customer_names,
            json_mode=self._wants_json(kwargs),
            tools=kwargs.get("tools") or None,
            tool_choice=kwargs.get("tool_choice"),
            temperature=kwargs.get("temperature", self.temperature),
        )
        return ChatResult(generations=[ChatGeneration(message=_to_ai_message(res))])

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        if kwargs.get("tools") or self._wants_json(kwargs):
            # 工具调用、JSON 模式不逐块流式：一次非流式调用，产出一个分块
            result = await self._agenerate(messages, stop, run_manager, **kwargs)
            msg = result.generations[0].message
            chunk = ChatGenerationChunk(message=_to_ai_chunk(msg))
            if run_manager:
                await run_manager.on_llm_new_token(_text_of(msg), chunk=chunk)
            yield chunk
            return
        stream = self.client.stream_chat(
            convert_to_openai_messages(messages),
            masker=self._masker(),
            customer_names=self.customer_names,
            temperature=kwargs.get("temperature", self.temperature),
        )
        async for piece in stream:
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=piece))
            if run_manager:
                await run_manager.on_llm_new_token(piece, chunk=chunk)
            yield chunk
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="", response_metadata={"model_name": stream.model, "used_backup": stream.used_backup}
            )
        )


def _to_ai_message(res: LLMResult) -> AIMessage:
    calls, invalid = [], []
    for tc in res.tool_calls:
        raw = tc.get("arguments")
        try:
            args = json.loads(raw) if isinstance(raw, str) and raw else (raw or {})
            if not isinstance(args, dict):
                raise ValueError("工具参数不是 JSON 对象")
            calls.append(tool_call(name=tc.get("name") or "", args=args, id=tc.get("id")))
        except ValueError as exc:  # json.JSONDecodeError 也是 ValueError
            invalid.append(
                invalid_tool_call(
                    name=tc.get("name"),
                    args=raw if isinstance(raw, str) else None,
                    id=tc.get("id"),
                    error=str(exc),
                )
            )
    usage = None
    if res.usage:
        p, c = res.usage.get("prompt_tokens", 0), res.usage.get("completion_tokens", 0)
        usage = {"input_tokens": p, "output_tokens": c, "total_tokens": p + c}
    return AIMessage(
        content=res.content,
        tool_calls=calls,
        invalid_tool_calls=invalid,
        usage_metadata=usage,
        response_metadata={"model_name": res.model, "used_backup": res.used_backup},
    )


def _to_ai_chunk(msg: BaseMessage) -> AIMessageChunk:
    assert isinstance(msg, AIMessage)  # noqa: S101 - _agenerate 只产出 AIMessage
    chunks = [
        tool_call_chunk(name=tc["name"], args=json.dumps(tc["args"], ensure_ascii=False), id=tc.get("id"), index=i)
        for i, tc in enumerate(msg.tool_calls)
    ]
    return AIMessageChunk(
        content=msg.content,
        tool_call_chunks=chunks,
        usage_metadata=msg.usage_metadata,
        response_metadata=msg.response_metadata,
    )


# ---------------------------------------------------------------------------
# 单例
# ---------------------------------------------------------------------------
_client: LLMClient | None = None


def build_default_client() -> LLMClient:
    s = get_settings()
    # 2026-12-08 开发者定：不再使用 DeepSeek，全部走百炼（qwen-plus）。
    # 只有一个 provider 时它享受主模型的 1/2/4 秒重试（共 4 次），仍失败抛 1001；
    # used_backup 恒为 False，链路里的"备用模型"降级标记不会再出现。
    providers = [
        Provider(
            "dashscope",
            s.BACKUP_LLM_MODEL,
            ChatOpenAITransport(s.DASHSCOPE_API_KEY.get_secret_value(), s.DASHSCOPE_BASE_URL, "百炼"),
        ),
    ]
    return LLMClient(
        providers,
        retry_delays=s.LLM_RETRY_DELAYS,
        temperature=s.LLM_TEMPERATURE,
        timeout=s.LLM_TIMEOUT_SECONDS,
    )


def get_llm_client() -> LLMClient:
    global _client
    if _client is None:
        _client = build_default_client()
    return _client


def set_llm_client(client: LLMClient | None) -> None:
    """测试里注入假客户端；传 None 恢复默认。"""
    global _client
    _client = client
