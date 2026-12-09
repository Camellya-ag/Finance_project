"""Agent 执行骨架（架构 3.2，FR-802，OQ-39）。

handle() / handle_stream() 是模板方法，子类不覆写，只实现钩子。每次请求跑一遍 LangGraph 图
（app/ai/workflows/base_graph.py，节点与条件边见那里的说明），编译后的图按 Agent 类缓存：

    召回短期记忆 → 归档用户消息 → classify_intent → 置信度低于阈值则追问
    → authorize(via_agent=本 Agent) → get_handler(intent)(ctx) → 回复脱敏 → 归档助手消息 → 事件广播（空实现）

对原功能设计伪代码的 4 处修正（架构 3.2）在这里落地：
1. 全程 async；2. 用户消息先写归档，回复完成再补写；图中途停下（异常、客户端断开）时由 _run 的 finally
   补写助手消息（有多少写多少），用户行一定留着（OQ-21）；
3. 授权节点在意图分类之后、处理之前；4. 不阻塞等待确认（二次确认由业务操作 Agent 的子图跨轮完成）。

钩子：classify_intent、get_handler、_intent_threshold、_scenario_name、required_permission、build_resource、
_publish_event，以及可选的 build_handler_graph（子图扩展点，见 base_graph.py）；
类属性 name、entry_permission、capabilities（能力上限，经 register_agent_capabilities 登记给 authorize）。
"""

from __future__ import annotations

import logging
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.client import LLMClient, LLMUnavailableError, get_llm_client
from app.ai.memory.short_term import ShortTermMemory, get_short_term_memory
from app.ai.tracing import TraceRecorder, current_trace
from app.core.mask import PlaceholderMasker, mask_text
from app.core.security.policy import register_agent_capabilities
from app.core.security.principal import Principal

if TYPE_CHECKING:
    from langgraph.graph import StateGraph
    from langgraph.graph.state import CompiledStateGraph

logger = logging.getLogger("app.agent")

DEFAULT_INTENT_THRESHOLD = 0.6
CLARIFY_INTENT = "clarify"
DEFAULT_CLARIFY_TEXT = (
    "我不太确定您想了解什么。请再具体描述一下，例如想咨询哪款产品、哪项政策，或要查询本人的持仓、交易进度。"
)
HISTORY_TURN_MESSAGES = 10  # 提示词里最多带最近 10 条消息（5 轮）

_COMPILED_GRAPHS: dict[type, Any] = {}  # Agent 类 → 编译好的骨架图（AgentBase.compiled_graph）


@dataclass
class AgentRequest:
    session_id: str
    message: str
    principal: Principal
    customer_id: int | None = None  # 员工代客户咨询时指定；客户角色只能是本人
    context: dict[str, Any] | None = None
    confirm_token: str | None = None
    trace_id: str | None = None


@dataclass
class IntentResult:
    name: str
    confidence: float
    standalone_query: str | None = None  # 结合上文改写后的独立问句，用于检索
    clarify_question: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class HandlerResult:
    """handler 的输出：text（整段）或 stream（逐块的文本迭代器）二选一。"""

    text: str | None = None
    stream: AsyncIterator[str] | None = None
    source_references: list[dict[str, Any]] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentReply:
    session_id: str
    turn_no: int
    agent_type: str
    reply: str
    intent: str
    confidence: float
    source_references: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)
    trace_id: str | None = None

    def to_data(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "turn_no": self.turn_no,
            "trace_id": self.trace_id,
            "agent_type": self.agent_type,
            "reply": self.reply,
            "intent": self.intent,
            "confidence": self.confidence,
            "source_references": self.source_references,
            "tool_calls": self.tool_calls,
            "suggestions": self.suggestions,
            "degraded": self.degraded,
            **self.extras,
        }


@dataclass
class AgentEvent:
    type: Literal["meta", "delta", "final"]
    data: Any


@dataclass
class AgentContext:
    request: AgentRequest
    db: AsyncSession
    stream: bool
    agent: AgentBase
    turn_no: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)
    intent: IntentResult | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)
    tracer: TraceRecorder | None = None
    masker: PlaceholderMasker = field(default_factory=PlaceholderMasker)  # 每个请求一个，不落盘
    # 长期记忆召回的产出（OQ-52）：memory_block 是注入提示词的文本块，memory_units_recalled
    # 是被采用的记忆单元（含 final_score），召回失败时 memory_recall_failed 置真并降级为空。
    memory_block: str = ""
    memory_units_recalled: list[dict[str, Any]] = field(default_factory=list)
    memory_customer_id: int | None = None
    # 授权节点的判定快照（仅用于调用链路展示）：由 authorize_intent 在调用 authorize 前写入，
    # trace 埋点只读不再二次调用钩子（钩子可能有测试替身的调用计数副作用）。
    authz_permission: str = ""
    authz_resource: str = ""

    @property
    def principal(self) -> Principal:
        return self.request.principal

    @property
    def message(self) -> str:
        return self.request.message

    @property
    def llm(self) -> LLMClient:
        return self.agent.llm

    def add_degraded(self, reason: str) -> None:
        if reason not in self.degraded:
            self.degraded.append(reason)


Handler = Callable[[AgentContext], Awaitable[HandlerResult]]


class AgentBase(ABC):
    name: ClassVar[str]  # customer / advisor / risk / analyst / operator
    label: ClassVar[str]  # 归档里的 agent_type 中文名（表设计 3.9）
    entry_permission: ClassVar[str]  # 进入对话的权限码，如 chat.customer（路由层做角色级判定）
    capabilities: ClassVar[frozenset[str]] = frozenset()  # 能力上限（权限码集合）
    fallback_text: ClassVar[str] = ""  # LLM 主备都失败时的兜底话术
    # 低置信追问的默认话术（OQ 验收修复 2026-12-09）：分类器没写出 clarify_question 时用；
    # 默认是客服向模板，风控、投顾等员工向 Agent 必须覆写，避免角色错配。
    clarify_default_text: ClassVar[str] = ""
    # 记忆闭环开关（OQ-52）：默认关，客服/投顾显式打开。
    # memory_recall：recall 节点顺带召回长期记忆（场景重排后放 ctx.memory_block / ctx.memory_units_recalled）
    # memory_extraction：publish 节点后异步触发自动抽取（后台任务，绝不阻塞对话）
    memory_recall: ClassVar[bool] = False
    memory_extraction: ClassVar[bool] = False

    def __init__(self, llm: LLMClient | None = None, memory: ShortTermMemory | None = None) -> None:
        self._llm = llm
        self._memory = memory
        register_agent_capabilities(self.name, self.capabilities)

    @property
    def llm(self) -> LLMClient:
        return self._llm if self._llm is not None else get_llm_client()

    @property
    def memory(self) -> ShortTermMemory:
        return self._memory if self._memory is not None else get_short_term_memory()

    # -- 钩子 -------------------------------------------------------------------
    @abstractmethod
    async def classify_intent(self, ctx: AgentContext) -> IntentResult: ...

    @abstractmethod
    def get_handler(self, intent: str) -> Handler: ...

    @abstractmethod
    def required_permission(self, intent: str) -> str:
        """意图 → 授权项（权限码）。"""

    def build_resource(self, ctx: AgentContext, intent: IntentResult) -> Any:
        """意图涉及的对象（如 CustomerResource），没有则 None。"""
        return None

    def _intent_threshold(self) -> float:
        return DEFAULT_INTENT_THRESHOLD

    @abstractmethod
    def _scenario_name(self) -> str:
        """记忆召回的场景名（中期记忆重排用，D2 先留钩子）。"""

    async def _publish_event(self, ctx: AgentContext, reply: AgentReply) -> None:  # noqa: B027
        """事件广播钩子，本期为空实现（架构 4.6 的事件总线后续接入）。"""

    @classmethod
    def build_handler_graph(cls) -> StateGraph | None:
        """子图扩展点：返回未编译的 StateGraph 时，它替换骨架图里的"处理"节点（get_handler 不再被调用）。

        状态继承 base_graph.AgentGraphState，context_schema 用 base_graph.AgentRun，结束时写出 state["result"]。
        用法与约定见 app/ai/workflows/base_graph.py 的模块说明。默认 None：处理节点调用 get_handler(intent)(ctx)。
        """
        return None

    @classmethod
    def compiled_graph(cls) -> CompiledStateGraph:
        """本 Agent 类的骨架图（首次使用时编译，按类缓存）。"""
        graph = _COMPILED_GRAPHS.get(cls)
        if graph is None:
            from app.ai.workflows.base_graph import build_agent_graph  # 延迟导入：base_graph 依赖本模块的类型

            graph = build_agent_graph(cls.build_handler_graph(), name=f"{cls.name}_agent")
            _COMPILED_GRAPHS[cls] = graph
        return graph

    # -- 模板方法（子类不要覆写）------------------------------------------------
    async def handle(self, request: AgentRequest, db: AsyncSession) -> AgentReply:
        final: AgentReply | None = None
        async for event in self._run(request, db, stream=False):
            if event.type == "final":
                final = event.data
        assert final is not None  # noqa: S101 - _run 要么产出 final 要么抛异常
        return final

    def handle_stream(self, request: AgentRequest, db: AsyncSession) -> AsyncIterator[AgentEvent]:
        return self._run(request, db, stream=True)

    async def _run(self, request: AgentRequest, db: AsyncSession, *, stream: bool) -> AsyncIterator[AgentEvent]:
        """跑骨架图，把节点写出的事件原样转出；图中途停下时在 finally 里补做归档和事件广播。"""
        from app.ai.workflows.base_graph import AgentRun, archive_assistant, publish_reply

        register_agent_capabilities(self.name, self.capabilities)  # 幂等；防止登记表被重置后失效
        request.trace_id = request.trace_id or uuid.uuid4().hex
        tracer = TraceRecorder(request.trace_id)
        trace_token = current_trace.set(tracer)
        ctx = AgentContext(request=request, db=db, stream=stream, agent=self, tracer=tracer)
        run = AgentRun(ctx=ctx, lockstep=True)
        status = "error"
        final_event: AgentEvent | None = None
        partial: list[str] = []  # 已经送到消费方的 delta
        events = self.compiled_graph().astream({"message": request.message}, context=run, stream_mode="custom")
        try:
            async with aclosing(events):
                async for event in events:
                    if event.type == "final":
                        # 等归档与链路写入完成后再对外发送 final，收到后即可查询链路。
                        final_event = event
                    else:
                        if event.type == "delta":
                            partial.append(event.data)
                        yield event
                    run.delivered()
            status = "success"
        except LLMUnavailableError as exc:
            if run.user_archived:
                run.final_text = self.fallback_text or None
                exc.data = {
                    "reply": self.fallback_text,
                    "session_id": request.session_id,
                    "turn_no": ctx.turn_no,
                    "agent_type": self.name,
                    "fallback": True,
                }
            raise
        finally:
            # 用户消息归档之后图才可能"中途停下"：补写助手消息（有完整回复写完整的，否则有多少写多少），
            # 已经发出 final 的补做事件广播。图正常走完时这两步已在节点里做过，这里跳过。
            if run.user_archived:
                if not run.assistant_archive_started:
                    text = run.final_text if run.final_text is not None else (mask_text("".join(partial)) or None)
                    await archive_assistant(run, text)
                if run.reply is not None and not run.publish_started:
                    await publish_reply(run)
            try:
                if run.user_archived:
                    for call in ctx.tool_calls:
                        tool = str(call.get("tool", ""))
                        if tool and all(c.isalnum() or c in "_." for c in tool) and len(tool) <= 80:
                            kind = "confirm" if tool == "OrderService.confirm" else "tool"
                            with tracer.span("调用记录", kind, {
                                "tool": tool, "result": str(call.get("status", ""))[:20],
                                "execution_time_ms": call.get("execution_time_ms", 0),
                            }):
                                pass
                    if run.reply and run.reply.extras.get("status") == "pending_confirm":
                        with tracer.span("生成待确认操作", "confirm", {"action": "create"}):
                            pass
                    intent = {"name": ctx.intent.name, "confidence": ctx.intent.confidence} if ctx.intent else None
                    await tracer.save(user_id=request.principal.user_id, session_id=request.session_id,
                                      turn_no=ctx.turn_no, agent_type=self.name, intent=intent,
                                      degraded=ctx.degraded, status=status)
            finally:
                current_trace.reset(trace_token)
        if final_event is not None:
            yield final_event


def history_as_messages(history: list[dict[str, Any]], limit: int = HISTORY_TURN_MESSAGES) -> list[dict[str, str]]:
    return [{"role": m["role"], "content": m["content"]} for m in history[-limit:]]
