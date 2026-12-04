"""LLM 客户端（架构 4.9、4.10，FR-806）。

- 主模型 DeepSeek，备用模型千问（百炼），都走 OpenAI 兼容接口（openai.AsyncOpenAI）。
- 超时或连接错误：主模型按 LLM_RETRY_DELAYS（1、2、4 秒）重试，仍失败切备用模型（备用只试一次）；
  两个都失败抛 LLMUnavailableError（业务码 1001，HTTP 200）。
- 没配 API Key 的模型直接跳过，不重试、不睡眠；都没配时同样抛 1001，不在导入时崩溃。
- 送出前用每个请求一个的 PlaceholderMasker 把证件号、手机号、银行卡、客户姓名换成占位符，
  收到后还原；流式输出里被分块拆开的占位符也能还原。
- 传输层（LLMTransport）和 sleep 都可注入，测试里用假的实现，不联网、不等待。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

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
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


class LLMTransport(Protocol):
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


class OpenAICompatTransport:
    """openai.AsyncOpenAI 的薄封装，把 SDK 异常归类为可重试 / 不可重试。"""

    def __init__(self, api_key: str, base_url: str, provider_name: str) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._name = provider_name
        self._client: Any = None

    def _get_client(self) -> Any:
        if not self._api_key:
            raise LLMPermanentError(f"{self._name} 的 API Key 未配置")
        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(api_key=self._api_key, base_url=self._base_url, max_retries=0)
        return self._client

    @staticmethod
    def _classify(exc: Exception) -> Exception:
        import openai

        if isinstance(exc, openai.APITimeoutError | openai.APIConnectionError | TimeoutError):
            return LLMTransientError(type(exc).__name__)
        if isinstance(exc, openai.APIStatusError):
            if exc.status_code == 429 or exc.status_code >= 500:
                return LLMTransientError(f"HTTP {exc.status_code}")
            return LLMPermanentError(f"HTTP {exc.status_code}")
        return LLMPermanentError(type(exc).__name__)

    async def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float,
        request_timeout: float,
        json_mode: bool = False,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResult:
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "timeout": request_timeout,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if tools:
            kwargs["tools"] = tools
        try:
            resp = await client.chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 统一归类后重抛
            raise self._classify(exc) from exc
        msg = resp.choices[0].message
        tool_calls = [
            {"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments}
            for tc in (getattr(msg, "tool_calls", None) or [])
        ]
        usage: dict[str, int] = {}
        if getattr(resp, "usage", None):
            usage = {"prompt_tokens": resp.usage.prompt_tokens, "completion_tokens": resp.usage.completion_tokens}
        return LLMResult(content=msg.content or "", model=model, tool_calls=tool_calls, usage=usage)

    async def stream(
        self, *, model: str, messages: list[dict[str, Any]], temperature: float, request_timeout: float
    ) -> AsyncIterator[str]:
        client = self._get_client()
        try:
            resp = await client.chat.completions.create(
                model=model, messages=messages, temperature=temperature, timeout=request_timeout, stream=True
            )
            async for chunk in resp:
                if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except Exception as exc:  # noqa: BLE001
            raise self._classify(exc) from exc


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
        out = []
        for m in messages:
            m2 = dict(m)
            if isinstance(m2.get("content"), str):
                m2["content"] = masker.mask(m2["content"], list(names))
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
    ) -> LLMResult:
        masker = masker or PlaceholderMasker()
        masked = self._mask_messages(messages, masker, customer_names)
        temp = self._temperature if temperature is None else temperature
        last: Exception | None = None
        for idx, prov in enumerate(self._providers):
            total = self._attempts(idx, prov)
            for attempt in range(total):
                try:
                    async with asyncio.timeout(self._timeout + 1):
                        res = await prov.transport.chat(
                            model=prov.model,
                            messages=masked,
                            temperature=temp,
                            request_timeout=self._timeout,
                            json_mode=json_mode,
                            tools=tools,
                        )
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
            for idx, prov in enumerate(self._providers):
                total = self._attempts(idx, prov)
                for attempt in range(total):
                    restorer = _StreamRestorer(masker)
                    started = False
                    try:
                        async for piece in prov.transport.stream(
                            model=prov.model, messages=masked, temperature=temp, request_timeout=self._timeout
                        ):
                            started = True
                            out = restorer.feed(piece)
                            if out:
                                yield out
                        tail = restorer.flush()
                        if tail:
                            yield tail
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


# ---------------------------------------------------------------------------
# 单例
# ---------------------------------------------------------------------------
_client: LLMClient | None = None


def build_default_client() -> LLMClient:
    s = get_settings()
    providers = [
        Provider(
            "deepseek",
            s.DEEPSEEK_MODEL,
            OpenAICompatTransport(s.DEEPSEEK_API_KEY.get_secret_value(), s.DEEPSEEK_BASE_URL, "DeepSeek"),
        ),
        Provider(
            "dashscope",
            s.BACKUP_LLM_MODEL,
            OpenAICompatTransport(s.DASHSCOPE_API_KEY.get_secret_value(), s.DASHSCOPE_BASE_URL, "百炼"),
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
