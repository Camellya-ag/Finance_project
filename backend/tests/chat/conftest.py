"""对话与客服 Agent 测试的公共夹具。

- 假 LLM（FakeTransport）：按脚本分类、生成，不联网，记录每次调用；sleep 换成记录器，重试测试瞬间完成。
- 假检索器（FakeRetriever）：按集合返回预置的 RetrievalResult，记录调用参数。
- Redis 用 15 号库，只清理本组测试写的 session:chat-* 与 stream:* 键。
- Agent 能力上限登记表（policy.AGENT_CAPABILITIES）在每个测试里换成空字典，结束自动还原，
  不影响 test_policy.py 里"未登记 Agent 一律拒绝"的断言。
- 写库一律走 db_session（外层事务回滚）。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from app.ai.llm.client import LLMClient, LLMResult, LLMTransientError, Provider, set_llm_client
from app.ai.memory.short_term import set_short_term_memory
from app.ai.rag.contract import RetrievalHit, RetrievalResult, set_retriever
from app.core.database import get_redis
from app.core.security import policy as policy_mod

PRODUCT = "稳健增利债券A"


def new_sid() -> str:
    return f"chat-{uuid.uuid4().hex[:16]}"


# ---------------------------------------------------------------------------
# 假 LLM
# ---------------------------------------------------------------------------
class FakeTransport:
    """脚本化的 LLM 传输层。

    - intents：消息文本里含某个键，就按对应 (意图, 置信度) 分类；没命中返回低置信度。
    - 分类请求（json_mode）和生成请求分开记录：classify_calls、generate_calls。
    - 上文里出现产品名、而当前问题没写时，standalone_query 补上产品名（模拟指代消解）。
    - fail：先抛 LLMTransientError 的次数（None 表示一直失败）。
    """

    def __init__(self, name: str = "main") -> None:
        self.name = name
        self.intents: dict[str, tuple[str, float]] = {}
        self.classify_calls: list[list[dict[str, Any]]] = []
        self.generate_calls: list[list[dict[str, Any]]] = []
        self.model_calls: list[str] = []
        self.fail: int | None = 0
        self.answer: Callable[[list[dict[str, Any]]], str] = lambda msgs: "根据资料：该产品起投金额为1000元，申购后T+1确认。"
        self.stream_chunks: list[str] | None = None
        self.stream_fail_after: int | None = None  # 流式输出若干块之后抛错

    def _maybe_fail(self) -> None:
        if self.fail is None:
            raise LLMTransientError("boom")
        if self.fail > 0:
            self.fail -= 1
            raise LLMTransientError("boom")

    def _classify(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        text = messages[-1]["content"]
        intent, conf = "FAQ", 0.2
        for key, (i, c) in self.intents.items():
            if key in text:
                intent, conf = i, c
                break
        earlier = " ".join(m["content"] for m in messages[1:-1])
        standalone = text if PRODUCT in text or PRODUCT not in earlier else f"{PRODUCT} {text}"
        return {
            "intent": intent,
            "confidence": conf,
            "standalone_query": standalone,
            "clarify_question": "请问您想了解哪方面的内容？" if conf < 0.6 else "",
        }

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
        self.model_calls.append(model)
        self._maybe_fail()
        if json_mode:
            self.classify_calls.append(messages)
            return LLMResult(content=json.dumps(self._classify(messages), ensure_ascii=False))
        self.generate_calls.append(messages)
        return LLMResult(content=self.answer(messages))

    async def stream(
        self, *, model: str, messages: list[dict[str, Any]], temperature: float, request_timeout: float
    ) -> AsyncIterator[str]:
        self.model_calls.append(model)
        self._maybe_fail()
        self.generate_calls.append(messages)
        chunks = self.stream_chunks
        if chunks is None:
            text = self.answer(messages)
            chunks = [text[i : i + 6] for i in range(0, len(text), 6)]
        for n, c in enumerate(chunks):
            if self.stream_fail_after is not None and n >= self.stream_fail_after:
                raise LLMTransientError("mid-stream")
            yield c


class LLMKit:
    def __init__(self) -> None:
        self.main = FakeTransport("main")
        self.backup = FakeTransport("backup")
        self.sleeps: list[float] = []

        async def _sleep(seconds: float) -> None:
            self.sleeps.append(seconds)

        self.client = LLMClient(
            [Provider("main", "main-model", self.main), Provider("backup", "backup-model", self.backup)],
            retry_delays=(1.0, 2.0, 4.0),
            sleep=_sleep,
        )

    def script(self, mapping: dict[str, tuple[str, float]]) -> None:
        self.main.intents.update(mapping)
        self.backup.intents.update(mapping)


@pytest.fixture
def llm():
    kit = LLMKit()
    set_llm_client(kit.client)
    yield kit
    set_llm_client(None)


# ---------------------------------------------------------------------------
# 假检索器
# ---------------------------------------------------------------------------
def make_hit(
    collection: str = "product", source: str = "产品手册.txt", source_id: int = 11, score: float | None = 0.91
) -> RetrievalHit:
    return RetrievalHit(
        content=f"{PRODUCT}：风险等级 R2，起投金额 1000 元，申购后 T+1 确认份额。",
        score=score,
        source=source,
        source_id=source_id,
        title=f"{PRODUCT}产品说明",
        collection=collection,  # type: ignore[arg-type]
        chunk_index=0,
    )


class FakeRetriever:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result = RetrievalResult(hits=[make_hit()])
        self.results_by_collection: dict[str, RetrievalResult] = {}  # 按集合覆盖默认结果（跨集合补位测试用）
        self.raise_error: Exception | None = None

    async def retrieve(self, query, *, collection=None, top_k=None, min_score=None, access_scopes=frozenset({"公开"})):
        self.calls.append(
            {"query": query, "collection": collection, "access_scopes": frozenset(access_scopes), "top_k": top_k}
        )
        if self.raise_error:
            raise self.raise_error
        if collection in self.results_by_collection:
            return self.results_by_collection[collection]
        return self.result


@pytest.fixture
def retriever():
    r = FakeRetriever()
    set_retriever(r)
    yield r
    set_retriever(None)


# ---------------------------------------------------------------------------
# 环境隔离
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _isolated_capabilities(monkeypatch):
    monkeypatch.setattr(policy_mod, "AGENT_CAPABILITIES", {})


@pytest.fixture(autouse=True)
async def chat_redis():
    r = get_redis()

    async def _clear():
        keys = [k async for k in r.scan_iter(match="session:chat-*")]
        keys += [k async for k in r.scan_iter(match="stream:*")]
        if keys:
            await r.delete(*keys)

    await _clear()
    yield r
    await _clear()
    set_short_term_memory(None)


@pytest.fixture
async def tokens(client, world, redis_clean):
    """常用账号的请求头：客户 1/2、顾问 1/2（顾问 1 的名下客户是客户 1）。"""
    from tests.conftest import login

    out = {}
    for key in ("cust1", "cust2", "advisor1", "advisor2", "admin"):
        out[key] = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
    return out


def parse_sse(text: str) -> list[tuple[str | None, str]]:
    """把 SSE 文本拆成 [(event, data)]。"""
    events = []
    for block in text.split("\n\n"):
        block = block.strip("\n")
        if not block:
            continue
        ev = None
        data = []
        for line in block.split("\n"):
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data.append(line[6:])
        events.append((ev, "\n".join(data)))
    return events
