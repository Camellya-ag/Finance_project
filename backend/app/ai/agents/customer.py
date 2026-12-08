"""客服 Agent（FR-104、FR-105、FR-109，架构 3.2，OQ-39）。

意图 5 类：产品咨询、政策解读、FAQ、闲聊、转人工；另有 3 个内部意图：
持仓查询、交易进度（FR-109 只读查询本人数据）和业务办理（写操作请求，一律被能力上限拒绝，不执行）。

处理由 LangGraph 子图完成（app/ai/workflows/customer_graph.py，每类意图一个节点，条件边按意图分流）：
- 产品咨询 / 政策解读 / FAQ → 分别检索 product / policy / faq 集合，客户只召回"公开"资料，员工可召回全部（FR-108）。
  最高分低于阈值（RetrievalResult.below_threshold）→ 固定兜底话术，不调用 LLM；否则只依据命中的资料生成并带来源。
- 闲聊 → 简短回复，不检索。转人工 → 只给联系入口，不声称已接通。
- 持仓查询 / 交易进度 → 直接读 FinHoldings / FinTransaction，只读；客户只能查本人，员工须通过对象级授权。
- 能力上限只含只读权限码；员工在客服对话里要求申购，角色允许也会被能力上限拒绝（架构 4.2）。

意图分类在这里：chat_model(json_mode) 加 ChatPromptTemplate，用 PydanticOutputParser 解析成 IntentOutput。
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar

from langchain_core.exceptions import OutputParserException
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.runnables import RunnableLambda
from langgraph.graph import StateGraph
from pydantic import BaseModel, field_validator

from app.ai.agents.base import (
    AgentBase,
    AgentContext,
    Handler,
    IntentResult,
    history_as_messages,
)
from app.ai.agents.registry import register_agent
from app.ai.memory.short_term import meta_key
from app.ai.prompts import customer as prompts
from app.ai.workflows.customer_graph import (
    ALL_LABELS,
    CUSTOMER_INTENTS,
    DATA_INTENTS,
    FALLBACK_TEXT,
    HANDOFF_TEXT,
    KNOWLEDGE_INTENTS,
    NEED_CUSTOMER_TEXT,
    WRITE_INTENT,
    _checked_target,
    build_customer_handler_graph,
    suspicious_topic,
)
from app.core.security.policy import CustomerResource
from app.model.events import SuspiciousIntentPayload
from app.service.risk_engine import RiskEngine

__all__ = [
    "ALL_LABELS",
    "CUSTOMER_INTENTS",
    "DATA_INTENTS",
    "FALLBACK_TEXT",
    "HANDOFF_TEXT",
    "KNOWLEDGE_INTENTS",
    "NEED_CUSTOMER_TEXT",
    "WRITE_INTENT",
    "CustomerAgent",
    "IntentOutput",
]

logger = logging.getLogger("app.agent.customer")

_PERMISSION_BY_INTENT = {
    "产品咨询": "chat.customer",
    "政策解读": "chat.customer",
    "FAQ": "chat.customer",
    "闲聊": "chat.customer",
    "转人工": "chat.customer",
    "持仓查询": "profile.view",
    "交易进度": "transaction.view",
    # 风评查询与持仓同属画像数据读取，共用 profile.view 权限码
    "风评查询": "profile.view",
    # 可购产品走 chat.customer（权限名已含"产品列表与详情"），对象级授权由 build_resource 里的 DATA_INTENTS 覆盖
    "可购产品": "chat.customer",
    WRITE_INTENT: "order.purchase",  # 写操作：不在能力上限里，必被拒绝
}


class IntentOutput(BaseModel):
    """意图分类的结构化输出。字段宽松解析：值不合规时不抛错，由 classify_intent 按"未知、低置信"处理。"""

    intent: str = ""
    confidence: float = 0.0
    standalone_query: str | None = None
    clarify_question: str | None = None

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence(cls, v: Any) -> float:
        try:
            return max(0.0, min(1.0, float(v)))
        except (TypeError, ValueError):
            return 0.0

    @field_validator("intent", "standalone_query", "clarify_question", mode="before")
    @classmethod
    def _text(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()


@register_agent
class CustomerAgent(AgentBase):
    name: ClassVar[str] = "customer"
    label: ClassVar[str] = "客服"
    entry_permission: ClassVar[str] = "chat.customer"
    capabilities: ClassVar[frozenset[str]] = frozenset({"chat.customer", "profile.view", "transaction.view"})
    fallback_text: ClassVar[str] = FALLBACK_TEXT
    # 记忆闭环（OQ-52）：召回长期记忆注入生成提示词 + 对话后自动抽取
    memory_recall: ClassVar[bool] = True
    memory_extraction: ClassVar[bool] = True

    # -- 钩子 -------------------------------------------------------------------
    def _scenario_name(self) -> str:
        return "customer_service"

    def required_permission(self, intent: str) -> str:
        return _PERMISSION_BY_INTENT.get(intent, "chat.unknown")  # 不认识的意图：没有任何角色持有，失败即关闭

    def build_resource(self, ctx: AgentContext, intent: IntentResult) -> CustomerResource | None:
        # 请求里指定了客户，或意图要读客户数据：都要过对象级授权（客户只能是本人，员工须在名下）
        target = ctx.request.customer_id
        if target is None and intent.name in DATA_INTENTS:
            target = ctx.principal.customer_id
        return CustomerResource(target) if target is not None else None

    @classmethod
    def build_handler_graph(cls) -> StateGraph:
        return build_customer_handler_graph()

    def get_handler(self, intent: str) -> Handler:
        raise NotImplementedError("客服 Agent 的处理由 build_handler_graph() 的子图完成，不走 get_handler")

    async def _record_suspicious(self, ctx: AgentContext) -> None:
        from app.ai.workflows import customer_graph

        topic = suspicious_topic(ctx.message)
        customer_id = _checked_target(ctx)
        if not topic or customer_id is None:
            return
        redis = ctx.agent.memory.redis
        key = meta_key(ctx.request.session_id)
        count = await redis.hincrby(key, "suspicious_intent_count", 1)
        if count == 3:
            try:
                alert = await RiskEngine(ctx.db).record_suspicious_intent(customer_id, ctx.request.session_id, topic)
                await customer_graph.publish_event("suspicious_intent", "customer", SuspiciousIntentPayload(
                    alert_id=alert.id, customer_id=customer_id, session_id=ctx.request.session_id,
                    topic=topic, count=count,
                ))
            except Exception:  # noqa: BLE001 - 留待下一次重试
                await ctx.db.rollback()
                await redis.hincrby(key, "suspicious_intent_count", -1)
                logger.exception("可疑意图记录失败")

    # -- 意图分类 ----------------------------------------------------------------
    async def classify_intent(self, ctx: AgentContext) -> IntentResult:
        parser = PydanticOutputParser(pydantic_object=IntentOutput)

        def _note_backup(msg: Any) -> Any:
            if (getattr(msg, "response_metadata", None) or {}).get("used_backup"):
                ctx.add_degraded("llm_backup")
            return msg

        # JSON 模式：返回内容是一个 JSON 对象，字段见 prompts.CLASSIFY_SYSTEM
        chain = (
            prompts.CLASSIFY_PROMPT
            | ctx.llm.chat_model(masker=ctx.masker, json_mode=True)
            | RunnableLambda(_note_backup)
            | parser
        )
        try:
            out: IntentOutput = await chain.ainvoke(
                {"history": history_as_messages(ctx.history), "question": ctx.message}
            )
        except OutputParserException:  # JSON 解析或字段校验失败：不猜，按低置信度追问
            logger.warning("意图分类输出无法解析为 JSON")
            out = IntentOutput()
        try:
            await self._record_suspicious(ctx)
        except Exception:  # noqa: BLE001 - 留痕失败不阻断客服回复
            logger.exception("可疑意图计数失败")
        if out.intent not in ALL_LABELS:
            return IntentResult(name="未知", confidence=0.0, clarify_question=out.clarify_question or None)
        return IntentResult(
            name=out.intent,
            confidence=out.confidence,
            standalone_query=out.standalone_query or None,
            clarify_question=out.clarify_question or None,
        )
