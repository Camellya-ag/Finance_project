"""Agent 执行骨架（架构 3.2，FR-802）。

handle() / handle_stream() 是模板方法，子类不覆写，只实现钩子：

    召回短期记忆 → 归档用户消息 → classify_intent → 置信度低于阈值则追问
    → authorize(via_agent=本 Agent) → get_handler(intent)(ctx) → 回复脱敏 → 归档助手消息 → 事件广播（空实现）

对原功能设计伪代码的 4 处修正（架构 3.2）在这里落地：
1. 全程 async；2. 用户消息先写归档，回复完成再补写，try/finally 保证中途异常也留着用户行（OQ-21）；
3. 授权钩子在意图分类之后、handler 之前；4. 不阻塞等待确认（本 Agent 只读，没有确认环节）。

钩子：classify_intent、get_handler、_intent_threshold、_scenario_name、required_permission、build_resource，
类属性 name、entry_permission、capabilities（能力上限，经 register_agent_capabilities 登记给 authorize）。
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.client import LLMClient, LLMUnavailableError, get_llm_client
from app.ai.memory.short_term import ShortTermMemory, get_short_term_memory, write_archive_row
from app.core.mask import PlaceholderMasker, mask_text
from app.core.security.policy import authorize, register_agent_capabilities
from app.core.security.principal import Principal

logger = logging.getLogger("app.agent")

DEFAULT_INTENT_THRESHOLD = 0.6
CLARIFY_INTENT = "clarify"
DEFAULT_CLARIFY_TEXT = (
    "我不太确定您想了解什么。请再具体描述一下，例如想咨询哪款产品、哪项政策，或要查询本人的持仓、交易进度。"
)
HISTORY_TURN_MESSAGES = 10  # 提示词里最多带最近 10 条消息（5 轮）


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

    def to_data(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "turn_no": self.turn_no,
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
    masker: PlaceholderMasker = field(default_factory=PlaceholderMasker)  # 每个请求一个，不落盘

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
        register_agent_capabilities(self.name, self.capabilities)  # 幂等；防止登记表被重置后失效
        sid = request.session_id
        mem = self.memory
        ctx = AgentContext(request=request, db=db, stream=stream, agent=self)
        archive_customer_id = request.customer_id or request.principal.customer_id

        # 1. 召回（不含本轮消息），分配轮次号
        ctx.history = await mem.recall(sid)
        ctx.turn_no = await mem.next_turn(sid)

        # 2. 用户消息到达就先归档、先进短期记忆（失败也不丢）
        masked_message = mask_text(request.message) or ""
        await write_archive_row(
            db,
            session_id=sid,
            turn_no=ctx.turn_no,
            role="user",
            user_id=request.principal.user_id,
            agent_type=self.label,
            content=request.message,
            customer_id=archive_customer_id,
            trace_id=request.trace_id,
        )
        await mem.append(sid, "user", masked_message, turn_no=ctx.turn_no)

        final_text: str | None = None
        partial: list[str] = []
        intent_name: str | None = None
        completed = False
        reply: AgentReply | None = None
        try:
            # 3. 意图分类
            intent = await self.classify_intent(ctx)
            ctx.intent = intent
            if intent.confidence < self._intent_threshold():
                intent_name = CLARIFY_INTENT
                result = HandlerResult(text=intent.clarify_question or DEFAULT_CLARIFY_TEXT)
            else:
                intent_name = intent.name
                # 4. 授权：角色 → Agent 能力上限 → 对象级（任何一步不过抛 ForbiddenError）
                await authorize(
                    request.principal,
                    self.required_permission(intent.name),
                    self.build_resource(ctx, intent),
                    via_agent=self.name,
                    db=db,
                )
                # 5. 核心逻辑
                result = await self.get_handler(intent.name)(ctx)

            yield AgentEvent(
                "meta",
                {
                    "session_id": sid,
                    "turn_no": ctx.turn_no,
                    "intent": intent_name,
                    "confidence": intent.confidence,
                },
            )
            if result.stream is not None:
                async for piece in result.stream:
                    partial.append(piece)
                    yield AgentEvent("delta", piece)
                raw = "".join(partial)
            else:
                raw = result.text or ""
                partial.append(raw)
                yield AgentEvent("delta", raw)

            # 6. 回复脱敏
            final_text = mask_text(raw) or ""
            reply = AgentReply(
                session_id=sid,
                turn_no=ctx.turn_no,
                agent_type=self.name,
                reply=final_text,
                intent=intent_name,
                confidence=intent.confidence,
                source_references=result.source_references,
                tool_calls=ctx.tool_calls,
                suggestions=result.suggestions,
                degraded=ctx.degraded,
                extras=result.extras,
            )
            completed = True
            yield AgentEvent("final", reply)
        except LLMUnavailableError as exc:
            final_text = self.fallback_text or None
            exc.data = {
                "reply": self.fallback_text,
                "session_id": sid,
                "turn_no": ctx.turn_no,
                "agent_type": self.name,
                "fallback": True,
            }
            raise
        finally:
            # 7. 归档助手消息：有完整回复就写完整的；否则（异常、断开）有多少写多少
            text = final_text if final_text is not None else (mask_text("".join(partial)) or None)
            if text:
                await write_archive_row(
                    db,
                    session_id=sid,
                    turn_no=ctx.turn_no,
                    role="assistant",
                    user_id=request.principal.user_id,
                    agent_type=self.label,
                    content=text,
                    customer_id=archive_customer_id,
                    intent=intent_name,
                    tool_calls=ctx.tool_calls,
                    trace_id=request.trace_id,
                )
                await mem.append(sid, "assistant", text, turn_no=ctx.turn_no, intent=intent_name)
            # 8. 事件广播
            if completed and reply is not None:
                await self._publish_event(ctx, reply)


def history_as_messages(history: list[dict[str, Any]], limit: int = HISTORY_TURN_MESSAGES) -> list[dict[str, str]]:
    return [{"role": m["role"], "content": m["content"]} for m in history[-limit:]]
