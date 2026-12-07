"""Agent 骨架图（LangGraph）：节点顺序与条件边、低置信追问、授权失败、处理异常与断开时的部分归档、子图扩展点（OQ-39）。

用一个只在测试里定义的 ProbeAgent，钩子按脚本返回并记录调用顺序；归档写在回滚的事务里，短期记忆用 Redis 15 号库。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, ClassVar

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from sqlalchemy import select

from app.ai.agents.base import AgentBase, AgentContext, AgentRequest, HandlerResult, IntentResult
from app.ai.agents.customer import CustomerAgent
from app.ai.memory.short_term import get_short_term_memory
from app.ai.workflows.base_graph import AgentGraphState, AgentRun
from app.core.database import get_redis
from app.core.exceptions import ForbiddenError
from app.core.security.policy import CustomerResource
from app.core.security.principal import principal_from_user
from app.model.entities import ConversationArchive
from tests.chat.conftest import new_sid

pytestmark = pytest.mark.db


class ProbeAgent(AgentBase):
    name: ClassVar[str] = "probe_graph"
    label: ClassVar[str] = "客服"  # 归档表 agent_type 有 CHECK 约束，借用已有取值
    entry_permission: ClassVar[str] = "chat.customer"
    capabilities: ClassVar[frozenset[str]] = frozenset({"chat.customer", "profile.view"})

    def __init__(self, *, intent: IntentResult, permission: str = "chat.customer", resource: Any = None, chunks: list[str] | None = None, text: str = "好的，已为您查询。", fail_after: int | None = None) -> None:
        super().__init__()
        self.trace: list[str] = []
        self.intent = intent
        self.permission = permission
        self.resource = resource
        self.chunks = chunks
        self.text = text
        self.fail_after = fail_after
        self.stream_closed = False
        self.published: list[Any] = []

    def _scenario_name(self) -> str:
        return "probe"

    async def classify_intent(self, ctx: AgentContext) -> IntentResult:
        self.trace.append("classify")
        return self.intent

    def required_permission(self, intent: str) -> str:
        self.trace.append("required_permission")
        return self.permission

    def build_resource(self, ctx: AgentContext, intent: IntentResult) -> Any:
        self.trace.append("build_resource")
        return self.resource

    def get_handler(self, intent: str):
        async def _handler(ctx: AgentContext) -> HandlerResult:
            self.trace.append(f"handler:{intent}")
            assert ctx.intent is self.intent and ctx.turn_no >= 1
            if self.chunks is None:
                return HandlerResult(text=self.text, suggestions=["再问一个"], extras={"k": 1})
            return HandlerResult(stream=self._stream(), source_references=[{"source": "a.txt"}])

        return _handler

    async def _stream(self) -> AsyncIterator[str]:
        try:
            for i, c in enumerate(self.chunks or []):
                if self.fail_after is not None and i >= self.fail_after:
                    raise RuntimeError("handler exploded mid-stream")
                yield c
        finally:
            self.stream_closed = True

    async def _publish_event(self, ctx: AgentContext, reply) -> None:
        self.trace.append("publish")
        self.published.append(reply)


async def _request(world, db, who: str = "cust1", text: str = "查一下", sid: str | None = None) -> AgentRequest:
    user = world.users[who]
    sid = sid or new_sid()
    await get_short_term_memory().ensure_session(sid, user.id, db)
    return AgentRequest(session_id=sid, message=text, principal=principal_from_user(user), trace_id="trace-g")


async def _rows(db, sid: str) -> list[tuple[str, str, str | None]]:
    rows = (
        await db.scalars(select(ConversationArchive).where(ConversationArchive.session_id == sid).order_by(ConversationArchive.id))
    ).all()
    return [(r.role, r.content, r.intent) for r in rows]


HIGH = IntentResult(name="查询", confidence=0.9)


# ---------------------------------------------------------------------------
# 图结构
# ---------------------------------------------------------------------------
def test_graph_nodes_and_edges():
    g = ProbeAgent.compiled_graph().get_graph()
    edges = {(e.source, e.target, e.conditional) for e in g.edges}
    assert edges == {
        ("__start__", "recall", False),
        ("recall", "archive_user", False),
        ("archive_user", "classify", False),
        ("classify", "clarify", True),
        ("classify", "authorize", True),
        ("clarify", "respond", False),
        ("authorize", "handle", False),
        ("handle", "respond", False),
        ("respond", "finalize", False),
        ("finalize", "archive_assistant", False),
        ("archive_assistant", "publish", False),
        ("publish", "__end__", False),
    }


def test_compiled_graph_is_cached_per_agent_class():
    assert ProbeAgent.compiled_graph() is ProbeAgent.compiled_graph()
    assert CustomerAgent.compiled_graph() is CustomerAgent.compiled_graph()
    assert ProbeAgent.compiled_graph() is not CustomerAgent.compiled_graph()


# ---------------------------------------------------------------------------
# 正常路径与条件边
# ---------------------------------------------------------------------------
async def test_normal_path_runs_nodes_in_order_and_archives(db_session, world):
    agent = ProbeAgent(intent=HIGH)
    req = await _request(world, db_session)
    reply = await agent.handle(req, db_session)
    assert agent.trace == ["classify", "required_permission", "build_resource", "handler:查询", "publish"]
    assert (reply.reply, reply.intent, reply.confidence, reply.agent_type) == ("好的，已为您查询。", "查询", 0.9, "probe_graph")
    assert reply.suggestions == ["再问一个"] and reply.extras == {"k": 1} and reply.turn_no == 1
    assert agent.published == [reply]
    assert await _rows(db_session, req.session_id) == [("user", "查一下", None), ("assistant", "好的，已为您查询。", "查询")]


async def test_stream_event_sequence(db_session, world):
    agent = ProbeAgent(intent=HIGH, chunks=["您的手机 138", "12345678 已登记。"])
    req = await _request(world, db_session)
    events = [(e.type, e.data) async for e in agent.handle_stream(req, db_session)]
    assert [t for t, _ in events] == ["meta", "delta", "delta", "final"]
    assert events[0][1] == {
        "session_id": req.session_id, "trace_id": req.trace_id, "turn_no": 1, "intent": "查询", "confidence": 0.9
    }
    assert [d for t, d in events if t == "delta"] == ["您的手机 138", "12345678 已登记。"]
    final = events[-1][1]
    assert final.reply == "您的手机 138****5678 已登记。"  # 回复脱敏
    assert final.source_references == [{"source": "a.txt"}]
    assert (await _rows(db_session, req.session_id))[1] == ("assistant", "您的手机 138****5678 已登记。", "查询")


async def test_trace_exists_when_final_is_delivered(db_session, world):
    agent = ProbeAgent(intent=HIGH)
    req = await _request(world, db_session)
    req.trace_id = new_sid()
    redis = get_redis()
    try:
        async for event in agent.handle_stream(req, db_session):
            if event.type == "final":
                assert await redis.exists(f"trace:{req.trace_id}")
    finally:
        await redis.delete(f"trace:{req.trace_id}")


async def test_low_confidence_skips_authorize_and_handler(db_session, world):
    agent = ProbeAgent(intent=IntentResult(name="查询", confidence=0.3, clarify_question="您想查持仓还是交易？"))
    req = await _request(world, db_session)
    events = [e async for e in agent.handle_stream(req, db_session)]
    assert agent.trace == ["classify", "publish"]
    assert events[0].data["intent"] == "clarify" and events[0].data["confidence"] == 0.3
    assert events[-1].data.reply == "您想查持仓还是交易？"
    assert await _rows(db_session, req.session_id) == [("user", "查一下", None), ("assistant", "您想查持仓还是交易？", "clarify")]


async def test_low_confidence_without_question_uses_default_text(db_session, world):
    from app.ai.agents.base import DEFAULT_CLARIFY_TEXT

    agent = ProbeAgent(intent=IntentResult(name="查询", confidence=0.0))
    reply = await agent.handle(await _request(world, db_session), db_session)
    assert reply.reply == DEFAULT_CLARIFY_TEXT and reply.intent == "clarify"


async def test_authorize_failure_is_403_after_user_row_archived(db_session, world):
    # order.purchase 不在本 Agent 的能力上限里：policy.authorize 拒绝
    agent = ProbeAgent(intent=HIGH, permission="order.purchase")
    req = await _request(world, db_session)
    events = []
    with pytest.raises(ForbiddenError) as ei:
        async for e in agent.handle_stream(req, db_session):
            events.append(e)
    assert ei.value.http_status == 403
    assert events == []  # 没有 meta
    assert agent.trace == ["classify", "required_permission", "build_resource"]  # 没进处理
    assert await _rows(db_session, req.session_id) == [("user", "查一下", None)]


async def test_object_level_authorize_goes_through_policy(db_session, world):
    other = world.users["cust2"].id
    agent = ProbeAgent(intent=HIGH, permission="profile.view", resource=CustomerResource(other))
    req = await _request(world, db_session)
    with pytest.raises(ForbiddenError):
        await agent.handle(req, db_session)
    assert "handler:查询" not in agent.trace


# ---------------------------------------------------------------------------
# 中途停下：异常、客户端断开
# ---------------------------------------------------------------------------
async def test_handler_exception_mid_stream_archives_partial(db_session, world):
    agent = ProbeAgent(intent=HIGH, chunks=["甲", "乙", "丙"], fail_after=2)
    req = await _request(world, db_session)
    got = []
    with pytest.raises(RuntimeError, match="mid-stream"):
        async for e in agent.handle_stream(req, db_session):
            got.append(e.type)
    assert got == ["meta", "delta", "delta"]
    assert await _rows(db_session, req.session_id) == [("user", "查一下", None), ("assistant", "甲乙", "查询")]
    assert "publish" not in agent.trace


async def test_client_disconnect_archives_only_delivered_deltas(db_session, world):
    agent = ProbeAgent(intent=HIGH, chunks=["甲", "乙", "丙"])
    req = await _request(world, db_session)
    gen = agent.handle_stream(req, db_session)
    assert (await anext(gen)).type == "meta"
    assert (await anext(gen)).data == "甲"
    await gen.aclose()  # 客户端断开
    assert agent.stream_closed is True  # LLM 流随之停止
    assert await _rows(db_session, req.session_id) == [("user", "查一下", None), ("assistant", "甲", "查询")]
    assert "publish" not in agent.trace


async def test_disconnect_right_after_final_still_archives_and_publishes(db_session, world):
    agent = ProbeAgent(intent=HIGH)
    req = await _request(world, db_session)
    gen = agent.handle_stream(req, db_session)
    types = []
    async for e in gen:
        types.append(e.type)
        if e.type == "final":
            break
    await gen.aclose()
    assert types == ["meta", "delta", "final"]
    assert await _rows(db_session, req.session_id) == [("user", "查一下", None), ("assistant", "好的，已为您查询。", "查询")]
    assert agent.trace[-1] == "publish" and len(agent.published) == 1


# ---------------------------------------------------------------------------
# 子图扩展点
# ---------------------------------------------------------------------------
class SubState(AgentGraphState, total=False):
    missing: list[str]  # 子图私有字段


async def _check(state: SubState, runtime: Runtime[AgentRun]) -> dict:
    ctx = runtime.context.ctx
    ctx.agent.trace.append(f"sub:check:{state['intent'].name}")
    amount = state["intent"].data.get("amount")
    return {"missing": [] if amount else ["amount"]}


async def _ask_more(state: SubState, runtime: Runtime[AgentRun]) -> dict:
    return {"result": HandlerResult(text="请问申购金额是多少？", extras={"status": "need_more_info", "missing": state["missing"]})}


async def _execute(state: SubState, runtime: Runtime[AgentRun]) -> dict:
    ctx = runtime.context.ctx
    return {"result": HandlerResult(text=f"已为用户 {ctx.principal.user_id} 准备申购 {state['intent'].data['amount']} 元。", extras={"status": "pending_confirm"})}


class SubgraphAgent(ProbeAgent):
    name: ClassVar[str] = "probe_subgraph"

    @classmethod
    def build_handler_graph(cls) -> StateGraph:
        g = StateGraph(SubState, context_schema=AgentRun)
        g.add_node("check", _check)
        g.add_node("ask_more", _ask_more)
        g.add_node("execute", _execute)
        g.add_edge(START, "check")
        g.add_conditional_edges("check", lambda s: "ask_more" if s["missing"] else "execute", ["ask_more", "execute"])
        g.add_edge("ask_more", END)
        g.add_edge("execute", END)
        return g

    def get_handler(self, intent: str):
        raise AssertionError("挂了子图后不应调用 get_handler")


async def test_subgraph_replaces_handle_node(db_session, world):
    agent = SubgraphAgent(intent=IntentResult(name="申购", confidence=0.95))
    req = await _request(world, db_session)
    reply = await agent.handle(req, db_session)
    assert reply.reply == "请问申购金额是多少？"
    assert reply.extras == {"status": "need_more_info", "missing": ["amount"]}
    assert agent.trace == ["classify", "required_permission", "build_resource", "sub:check:申购", "publish"]

    agent2 = SubgraphAgent(intent=IntentResult(name="申购", confidence=0.95, data={"amount": 1000}))
    events = [e async for e in agent2.handle_stream(await _request(world, db_session), db_session)]
    assert [e.type for e in events] == ["meta", "delta", "final"]
    assert events[-1].data.extras == {"status": "pending_confirm"}
    assert "missing" not in events[-1].data.to_data()  # 子图私有字段不进返回体
    assert SubgraphAgent.compiled_graph() is not ProbeAgent.compiled_graph()


async def test_subgraph_still_gated_by_low_confidence_and_authorize(db_session, world):
    low = SubgraphAgent(intent=IntentResult(name="申购", confidence=0.1))
    assert (await low.handle(await _request(world, db_session), db_session)).intent == "clarify"
    assert not any(t.startswith("sub:") for t in low.trace)

    denied = SubgraphAgent(intent=IntentResult(name="申购", confidence=0.9), permission="order.purchase")
    with pytest.raises(ForbiddenError):
        await denied.handle(await _request(world, db_session), db_session)
    assert not any(t.startswith("sub:") for t in denied.trace)
