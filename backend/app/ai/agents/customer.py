"""客服 Agent（FR-104、FR-105、FR-109，架构 3.2）。

意图 5 类：产品咨询、政策解读、FAQ、闲聊、转人工；另有 3 个内部意图：
持仓查询、交易进度（FR-109 只读查询本人数据）和业务办理（写操作请求，一律被能力上限拒绝，不执行）。

- 产品咨询 / 政策解读 / FAQ → 分别检索 product / policy / faq 集合，客户只召回"公开"资料，员工可召回全部（FR-108）。
  最高分低于阈值（RetrievalResult.below_threshold）→ 固定兜底话术，不调用 LLM；否则只依据命中的资料生成并带来源。
- 闲聊 → 简短回复，不检索。转人工 → 只给联系入口，不声称已接通。
- 持仓查询 / 交易进度 → 直接读 FinHoldings / FinTransaction，只读；客户只能查本人，员工须通过对象级授权。
- 能力上限只含只读权限码；员工在客服对话里要求申购，角色允许也会被能力上限拒绝（架构 4.2）。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any, ClassVar

from sqlalchemy import select

from app.ai.agents.base import (
    AgentBase,
    AgentContext,
    Handler,
    HandlerResult,
    IntentResult,
    history_as_messages,
)
from app.ai.agents.registry import register_agent
from app.ai.llm.client import LLMStream
from app.ai.prompts import customer as prompts
from app.ai.rag.contract import ALL_SCOPES, PUBLIC_ONLY, CollectionName, RetrievalHit
from app.ai.tools.base import ToolRequest
from app.ai.tools.rag_search import RagSearchTool
from app.core.exceptions import ForbiddenError
from app.core.security.policy import CustomerResource
from app.model.entities import FinHoldings, FinProduct, FinTransaction

logger = logging.getLogger("app.agent.customer")

FALLBACK_TEXT = "抱歉，我暂时无法回答这个问题。建议您拨打客服热线 400-XXX-XXXX 咨询人工客服。"
HANDOFF_TEXT = (
    "人工客服需要您主动联系，我这边无法为您转接。请拨打客服热线 400-XXX-XXXX，由人工客服为您处理。"
)
NEED_CUSTOMER_TEXT = "请先指定要查询的客户（请求里带上 customer_id），我再为您查询持仓或交易进度。"

KNOWLEDGE_INTENTS: dict[str, CollectionName] = {"产品咨询": "product", "政策解读": "policy", "FAQ": "faq"}
CUSTOMER_INTENTS = ("产品咨询", "政策解读", "FAQ", "闲聊", "转人工")  # FR-104 的 5 类
DATA_INTENTS = ("持仓查询", "交易进度")
WRITE_INTENT = "业务办理"
ALL_LABELS = (*CUSTOMER_INTENTS, *DATA_INTENTS, WRITE_INTENT)

_PERMISSION_BY_INTENT = {
    "产品咨询": "chat.customer",
    "政策解读": "chat.customer",
    "FAQ": "chat.customer",
    "闲聊": "chat.customer",
    "转人工": "chat.customer",
    "持仓查询": "profile.view",
    "交易进度": "transaction.view",
    WRITE_INTENT: "order.purchase",  # 写操作：不在能力上限里，必被拒绝
}

_SUGGESTIONS = {
    "产品咨询": ["这款产品风险高吗？", "起投金额是多少？"],
    "政策解读": ["适当性管理有哪些要求？", "风险测评多久有效？"],
    "FAQ": ["申购后多久确认？", "如何修改风险测评结果？"],
    "闲聊": ["有什么债券基金？", "帮我查一下我的持仓"],
    "转人工": [],
    "持仓查询": ["我的交易进度怎么样？"],
    "交易进度": ["我现在持有哪些产品？"],
}

_MAX_REF_CHARS = 800


def _fmt_money(v: Any) -> str:
    return "-" if v is None else f"{v:,.2f}"


@register_agent
class CustomerAgent(AgentBase):
    name: ClassVar[str] = "customer"
    label: ClassVar[str] = "客服"
    entry_permission: ClassVar[str] = "chat.customer"
    capabilities: ClassVar[frozenset[str]] = frozenset({"chat.customer", "profile.view", "transaction.view"})
    fallback_text: ClassVar[str] = FALLBACK_TEXT

    # -- 钩子 -------------------------------------------------------------------
    def _scenario_name(self) -> str:
        return "customer_service"

    def required_permission(self, intent: str) -> str:
        return _PERMISSION_BY_INTENT.get(intent, "chat.unknown")  # 不认识的意图：没有任何角色持有，失败即关闭

    def _target_customer(self, ctx: AgentContext) -> int | None:
        return ctx.request.customer_id or ctx.principal.customer_id

    def build_resource(self, ctx: AgentContext, intent: IntentResult) -> CustomerResource | None:
        # 请求里指定了客户，或意图要读客户数据：都要过对象级授权（客户只能是本人，员工须在名下）
        target = ctx.request.customer_id
        if target is None and intent.name in DATA_INTENTS:
            target = ctx.principal.customer_id
        return CustomerResource(target) if target is not None else None

    def get_handler(self, intent: str) -> Handler:
        if intent in KNOWLEDGE_INTENTS:
            return self._handle_knowledge
        handlers: dict[str, Handler] = {
            "闲聊": self._handle_chitchat,
            "转人工": self._handle_handoff,
            "持仓查询": self._handle_holdings,
            "交易进度": self._handle_transactions,
        }
        if intent not in handlers:
            raise ForbiddenError("不允许执行该操作")
        return handlers[intent]

    # -- 意图分类 ----------------------------------------------------------------
    async def classify_intent(self, ctx: AgentContext) -> IntentResult:
        messages = [
            {"role": "system", "content": prompts.CLASSIFY_SYSTEM},
            *history_as_messages(ctx.history),
            {"role": "user", "content": ctx.message},
        ]
        try:
            data, res = await ctx.llm.chat_json(messages, masker=ctx.masker)
        except ValueError:  # JSON 解析失败：不猜，按低置信度追问
            logger.warning("意图分类输出无法解析为 JSON")
            return IntentResult(name="未知", confidence=0.0)
        if res.used_backup:
            ctx.add_degraded("llm_backup")
        name = str(data.get("intent", "")).strip()
        try:
            confidence = float(data.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))
        if name not in ALL_LABELS:
            return IntentResult(name="未知", confidence=0.0, clarify_question=data.get("clarify_question") or None)
        return IntentResult(
            name=name,
            confidence=confidence,
            standalone_query=(data.get("standalone_query") or "").strip() or None,
            clarify_question=(data.get("clarify_question") or "").strip() or None,
        )

    # -- 知识类：RAG --------------------------------------------------------------
    async def _handle_knowledge(self, ctx: AgentContext) -> HandlerResult:
        assert ctx.intent is not None  # noqa: S101
        collection = KNOWLEDGE_INTENTS[ctx.intent.name]
        scopes = PUBLIC_ONLY if ctx.principal.is_customer else ALL_SCOPES
        resp = await RagSearchTool().run(
            ToolRequest(
                tool_name="rag_search",
                parameters={
                    "query": ctx.intent.standalone_query or ctx.message,
                    "collection": collection,
                    "access_scopes": scopes,
                },
                caller_agent=self.name,
                trace_id=ctx.request.trace_id,
            )
        )
        ctx.tool_calls.append(resp.to_call_record("rag_search"))
        for reason in resp.degraded_reasons:
            ctx.add_degraded(reason)

        result = resp.result if resp.ok else None
        if result is None or result.below_threshold or not result.hits:
            # FR-105：低于阈值直接兜底，不调用 LLM，保证不出现知识库外的产品名或数字
            return HandlerResult(text=FALLBACK_TEXT, extras={"fallback": True, "sources": []})

        refs = _source_references(result.hits)
        messages = [
            {"role": "system", "content": prompts.KNOWLEDGE_SYSTEM.format(references=_format_hits(result.hits))},
            *history_as_messages(ctx.history),
            {"role": "user", "content": ctx.message},
        ]
        suffix = "\n\n参考来源：" + "、".join(f"《{r['source']}》" for r in _unique_sources(refs))
        if result.degraded:
            suffix += "（检索服务降级，结果来自关键词检索）"
        return await self._generate(ctx, messages, suffix=suffix, refs=refs, intent=ctx.intent.name)

    async def _handle_chitchat(self, ctx: AgentContext) -> HandlerResult:
        messages = [
            {"role": "system", "content": prompts.CHITCHAT_SYSTEM},
            *history_as_messages(ctx.history, 4),
            {"role": "user", "content": ctx.message},
        ]
        return await self._generate(ctx, messages, suffix="", refs=[], intent="闲聊")

    async def _handle_handoff(self, ctx: AgentContext) -> HandlerResult:
        return HandlerResult(
            text=HANDOFF_TEXT,
            extras={
                "fallback": False,
                "sources": [],
                "handoff": {"type": "contact", "hotline": "400-XXX-XXXX"},
            },
        )

    async def _generate(
        self, ctx: AgentContext, messages: list[dict[str, Any]], *, suffix: str, refs: list[dict[str, Any]], intent: str
    ) -> HandlerResult:
        extras = {"fallback": False, "sources": refs}
        suggestions = _SUGGESTIONS.get(intent, [])
        if ctx.stream:
            stream = ctx.llm.stream_chat(messages, masker=ctx.masker)
            return HandlerResult(
                stream=_with_suffix(ctx, stream, suffix),
                source_references=refs,
                suggestions=suggestions,
                extras=extras,
            )
        res = await ctx.llm.chat(messages, masker=ctx.masker)
        if res.used_backup:
            ctx.add_degraded("llm_backup")
        return HandlerResult(
            text=res.content.strip() + suffix, source_references=refs, suggestions=suggestions, extras=extras
        )

    # -- 只读数据查询（FR-109）----------------------------------------------------
    def _checked_target(self, ctx: AgentContext) -> int | None:
        target = self._target_customer(ctx)
        # 授权钩子已经判过对象级；这里对"客户只能查本人"再复核一次，防止钩子被绕开
        if ctx.principal.is_customer and target != ctx.principal.customer_id:
            raise ForbiddenError("不允许执行该操作")
        return target

    async def _handle_holdings(self, ctx: AgentContext) -> HandlerResult:
        target = self._checked_target(ctx)
        if target is None:
            return HandlerResult(text=NEED_CUSTOMER_TEXT, extras={"fallback": False, "sources": []})
        stmt = (
            select(FinHoldings, FinProduct)
            .outerjoin(FinProduct, FinProduct.id == FinHoldings.product_id)
            .where(FinHoldings.customer_id == target, FinHoldings.status == "持有中")
            .order_by(FinHoldings.id)
        )
        rows = (await ctx.db.execute(stmt)).all()
        # 明细放结构化字段 holdings（字段名与投顾 Agent 一致，金额、份额是字符串），前端渲染成表格和图表；
        # 正文只给汇总，避免和表格重复（归档里存的也是这句汇总）
        holdings = [
            {
                "product_id": h.product_id,
                "product_code": p.product_code if p else None,
                "product_name": p.product_name if p else f"产品{h.product_id}",
                "product_type": p.product_type if p else None,
                "risk_level": p.risk_level if p else None,
                "shares": str(h.shares),
                "cost_amount": str(h.cost_amount),
                "current_value": str(h.current_value),
                "profit_loss": str(h.profit_loss),
            }
            for h, p in rows
        ]
        if not rows:
            text = "您目前没有持有中的产品。"
        else:
            total = sum((h.current_value or 0 for h, _ in rows), 0)
            pnl = sum((h.profit_loss or 0 for h, _ in rows), 0)
            text = (
                f"您当前持有 {len(rows)} 只产品，合计市值 {_fmt_money(total)} 元，"
                f"合计盈亏 {_fmt_money(pnl)} 元，明细见下表。"
            )
        return HandlerResult(
            text=text,
            suggestions=_SUGGESTIONS["持仓查询"],
            extras={"fallback": False, "sources": [], "holdings": holdings},
        )

    async def _handle_transactions(self, ctx: AgentContext) -> HandlerResult:
        target = self._checked_target(ctx)
        if target is None:
            return HandlerResult(text=NEED_CUSTOMER_TEXT, extras={"fallback": False, "sources": []})
        stmt = (
            select(FinTransaction, FinProduct)
            .outerjoin(FinProduct, FinProduct.id == FinTransaction.product_id)
            .where(FinTransaction.customer_id == target)
            .order_by(FinTransaction.trade_time.desc(), FinTransaction.id.desc())
            .limit(5)
        )
        rows = (await ctx.db.execute(stmt)).all()
        # 明细放结构化字段 transactions（字段同 API 2.7 交易进度，金额、份额是字符串），正文只给汇总
        transactions = [
            {
                "transaction_no": t.transaction_no,
                "transaction_type": t.transaction_type,
                "product_name": p.product_name if p else None,
                "amount": None if t.amount is None else str(t.amount),
                "shares": None if t.shares is None else str(t.shares),
                "status": t.status,
                "trade_time": t.trade_time.isoformat(sep=" ", timespec="seconds") if t.trade_time else None,
                "confirm_date": t.confirm_date.isoformat() if t.confirm_date else None,
            }
            for t, p in rows
        ]
        if not rows:
            text = "您近期没有交易记录。"
        else:
            pending = sum(1 for t, _ in rows if t.status == "待确认")
            text = f"您最近的 {len(rows)} 笔交易中，{pending} 笔待份额确认，明细见下表。"
        return HandlerResult(
            text=text,
            suggestions=_SUGGESTIONS["交易进度"],
            extras={"fallback": False, "sources": [], "transactions": transactions},
        )


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
def _source_references(hits: list[RetrievalHit]) -> list[dict[str, Any]]:
    return [{"source": h.source, "title": h.title, "source_id": h.source_id, "score": h.score} for h in hits]


def _unique_sources(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out = []
    for r in refs:
        if r["source"] not in seen:
            seen.add(r["source"])
            out.append(r)
    return out


def _format_hits(hits: list[RetrievalHit]) -> str:
    return "\n\n".join(
        f"[{i}] 来源《{h.source}》 {h.title}\n{h.content[:_MAX_REF_CHARS]}" for i, h in enumerate(hits, 1)
    )


async def _with_suffix(ctx: AgentContext, stream: LLMStream, suffix: str) -> AsyncIterator[str]:
    async for piece in stream:
        yield piece
    if stream.used_backup:
        ctx.add_degraded("llm_backup")
    if suffix:
        yield suffix
