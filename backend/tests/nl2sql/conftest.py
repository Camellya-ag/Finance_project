"""数据分析（NL2SQL）测试的公共夹具。

- 假 LLM（FakeAnalystTransport）：按系统提示词区分三类调用——意图分类、生成 SQL、结果解读，
  返回脚本里写好的内容，并记录每次调用的消息，用来断言注入了哪些视图、给 LLM 的是哪些行。不联网。
- 只读执行连本机 wealth_ro（nl2sql_ro）。world 夹具造的用户在回滚的事务里，只读账号看不到，
  所以需要真实数据的用例只用已提交的种子数据（产品），数据不够时跳过。
- Redis 用 15 号库，只清理本组测试写的 nl2sql:result:*、session:nl2sql-*、stream:* 键。
- Agent 能力上限登记表在每个测试里换成空字典，结束自动还原（同 tests/chat/conftest.py）。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.ai.llm.client import LLMClient, LLMResult, Provider, set_llm_client
from app.ai.memory.short_term import set_short_term_memory
from app.core.database import get_redis
from app.core.security import policy as policy_mod

PRODUCT_SQL = "SELECT product_name, product_type, expected_return FROM v_product ORDER BY product_id"


def new_sid() -> str:
    return f"nl2sql-{uuid.uuid4().hex[:16]}"


def body(sid: str, message: str = "各类型产品各有多少只？", **kw) -> dict:
    return {"session_id": sid, "message": message, **kw}


class FakeAnalystTransport:
    """脚本化的 LLM：

    - intents：问题含某个键 → (意图, 置信度)；没命中给"产品统计" 0.9。
    - sqls：问题含某个键 → 生成的 SQL；没命中用 PRODUCT_SQL。
    - interpret：解读文本。
    """

    def __init__(self) -> None:
        self.intents: dict[str, tuple[str, float]] = {}
        self.sqls: dict[str, str] = {}
        self.interpret = "共有若干只产品，股票基金最多。"
        self.classify_calls: list[list[dict[str, Any]]] = []
        self.generate_calls: list[list[dict[str, Any]]] = []
        self.interpret_calls: list[list[dict[str, Any]]] = []

    @staticmethod
    def _kind(messages: list[dict[str, Any]]) -> str:
        system = messages[0]["content"]
        if "意图分类器" in system:
            return "classify"
        if "SQL 专家" in system:
            return "generate"
        return "interpret"

    @staticmethod
    def _question(messages: list[dict[str, Any]]) -> str:
        return next(m["content"] for m in reversed(messages) if m["role"] == "user")

    def _respond(self, messages: list[dict[str, Any]]) -> str:
        kind = self._kind(messages)
        q = self._question(messages)
        if kind == "classify":
            self.classify_calls.append(messages)
            intent, conf = "产品统计", 0.9
            for key, value in self.intents.items():
                if key in q:
                    intent, conf = value
                    break
            return json.dumps({"intent": intent, "confidence": conf, "clarify_question": ""}, ensure_ascii=False)
        if kind == "generate":
            self.generate_calls.append(messages)
            sql = PRODUCT_SQL
            for key, value in self.sqls.items():
                if key in q:
                    sql = value
                    break
            return json.dumps({"sql": sql, "explanation": "按脚本"}, ensure_ascii=False)
        self.interpret_calls.append(messages)
        return self.interpret

    async def chat(self, *, model, messages, temperature, request_timeout, json_mode=False, tools=None) -> LLMResult:
        return LLMResult(content=self._respond(messages))

    async def stream(self, *, model, messages, temperature, request_timeout) -> AsyncIterator[str]:
        text = self._respond(messages)
        for i in range(0, len(text), 5):
            yield text[i : i + 5]


@pytest.fixture
def fake_llm():
    transport = FakeAnalystTransport()
    set_llm_client(LLMClient([Provider("main", "main-model", transport)], retry_delays=()))
    yield transport
    set_llm_client(None)


@pytest.fixture(autouse=True)
def _isolated_capabilities(monkeypatch):
    monkeypatch.setattr(policy_mod, "AGENT_CAPABILITIES", {})


@pytest.fixture(autouse=True)
async def nl2sql_redis():
    r = get_redis()

    async def _clear():
        keys = [k async for k in r.scan_iter(match="nl2sql:result:*")]
        keys += [k async for k in r.scan_iter(match="session:nl2sql-*")]
        keys += [k async for k in r.scan_iter(match="stream:*")]
        if keys:
            await r.delete(*keys)

    await _clear()
    yield r
    await _clear()
    set_short_term_memory(None)


@pytest.fixture
async def tokens(client, world, redis_clean):
    """各角色的请求头。"""
    from tests.conftest import login

    out = {}
    for key in ("cust1", "advisor1", "advisor2", "manager1", "risk", "admin"):
        out[key] = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
    return out


def parse_sse(text: str) -> list[tuple[str | None, str]]:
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
