"""客服 Agent 的处理子图（架构 3.2，OQ-39）。

CustomerAgent.build_handler_graph() 返回本模块的 build_customer_handler_graph()，骨架负责编译并挂到 handle 节点
（授权已经在骨架的 authorize 节点完成）。子图按意图走条件边，每类意图一个节点，节点做完直接结束：

    START ─ route_by_intent ─┬─ faq / product / policy   知识问答：KnowledgeRetriever 检索 → 阈值兜底或
                             │                            ChatPromptTemplate | chat_model 生成（LCEL），带来源
                             ├─ chitchat                 简短回复，不检索
                             ├─ handoff                  只给联系入口，不声称已接通
                             ├─ holdings / transactions  只读查本人持仓、交易进度（FR-109）
                             ├─ business                 业务办理：能力上限之外，一律拒绝（ForbiddenError）
                             └─ reject                   不认识的意图：同样拒绝（失败即关闭）

约定同 base_graph：节点读 runtime.context.ctx，产出 state["result"]（HandlerResult）；可疑意图留痕后发布事件。
meta、delta 由骨架的 respond 节点统一发出。知识问答和闲聊的流式输出以 HandlerResult.stream 交给 respond。

不在这里的东西（仍只在原处）：授权在 policy.authorize（骨架 authorize 节点）；脱敏在 core/mask.py
（chat_model 送出前换占位符、收到后还原；回复入库前由 finalize 脱敏）；检索的阈值、降级、访问范围过滤在 RAG 一侧。
访问范围由服务端按角色决定（客户只有"公开"，员工"公开、内部"），不经 LLM。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from langchain_core.documents import Document
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from sqlalchemy import select

from app.ai.agents.base import AgentContext, HandlerResult, history_as_messages
from app.ai.memory.short_term import meta_key
from app.ai.prompts import customer as prompts
from app.ai.rag.contract import ALL_SCOPES, PUBLIC_ONLY, CollectionName, RetrievalResult
from app.ai.rag.retrieval.langchain_retriever import KnowledgeRetriever
from app.ai.tools.base import BaseTool, Degraded, ToolRequest
from app.ai.workflows.base_graph import AgentGraphState, AgentRun
from app.core.exceptions import ForbiddenError
from app.model.entities import FinHoldings, FinProduct, FinTransaction
from app.model.events import SuspiciousIntentPayload
from app.service.events import publish_event
from app.service.risk_engine import RiskEngine

FALLBACK_TEXT = "抱歉，我暂时无法回答这个问题。建议您拨打客服热线 400-XXX-XXXX 咨询人工客服。"
HANDOFF_TEXT = "人工客服需要您主动联系，我这边无法为您转接。请拨打客服热线 400-XXX-XXXX，由人工客服为您处理。"
NEED_CUSTOMER_TEXT = "请先指定要查询的客户（请求里带上 customer_id），我再为您查询持仓或交易进度。"

KNOWLEDGE_INTENTS: dict[str, CollectionName] = {"产品咨询": "product", "政策解读": "policy", "FAQ": "faq"}
CUSTOMER_INTENTS = ("产品咨询", "政策解读", "FAQ", "闲聊", "转人工")  # FR-104 的 5 类
DATA_INTENTS = ("持仓查询", "交易进度")
WRITE_INTENT = "业务办理"
ALL_LABELS = (*CUSTOMER_INTENTS, *DATA_INTENTS, WRITE_INTENT)

# 意图 → 子图节点名；不在表里的意图走 reject
INTENT_NODES = {
    "FAQ": "faq",
    "产品咨询": "product",
    "政策解读": "policy",
    "闲聊": "chitchat",
    "转人工": "handoff",
    "持仓查询": "holdings",
    "交易进度": "transactions",
    WRITE_INTENT: "business",
}

SUGGESTIONS = {
    "产品咨询": ["这款产品风险高吗？", "起投金额是多少？"],
    "政策解读": ["适当性管理有哪些要求？", "风险测评多久有效？"],
    "FAQ": ["申购后多久确认？", "如何修改风险测评结果？"],
    "闲聊": ["有什么债券基金？", "帮我查一下我的持仓"],
    "转人工": [],
    "持仓查询": ["我的交易进度怎么样？"],
    "交易进度": ["我现在持有哪些产品？"],
}

_MAX_REF_CHARS = 800
_CHITCHAT_HISTORY = 4


def _fmt_money(v: Any) -> str:
    return "-" if v is None else f"{v:,.2f}"


# ---------------------------------------------------------------------------
# 知识问答：检索 + LCEL 生成
# ---------------------------------------------------------------------------
class _KnowledgeSearch(BaseTool):
    """用 KnowledgeRetriever 检索，仍走 BaseTool.run：3 秒超时、耗时统计、异常归类和写入归档的 tool_calls
    （{tool: "rag_search", status, execution_time_ms}）都沿用工具层的同一份实现，不另写一套。"""

    name = "rag_search"
    timeout_seconds = 3.0  # Embedding 1 秒 + Milvus 2 秒（架构 4.9），超时由 RAG 一侧转关键词检索

    async def _execute(self, parameters: dict[str, Any]) -> tuple[list[Document], RetrievalResult] | Degraded:
        retriever: KnowledgeRetriever = parameters["retriever"]
        docs, result = await retriever.asearch(parameters["query"])
        out = (docs, result)
        return Degraded(out, list(result.degraded)) if result.degraded else out


def knowledge_scopes(ctx: AgentContext) -> frozenset[Any]:
    """访问范围由服务端按角色决定（FR-108）：客户只召回公开，员工召回公开和内部。"""
    return PUBLIC_ONLY if ctx.principal.is_customer else ALL_SCOPES


def _format_docs(docs: list[Document]) -> str:
    return "\n\n".join(
        f"[{i}] 来源《{d.metadata['source']}》 {d.metadata['title']}\n{d.page_content[:_MAX_REF_CHARS]}"
        for i, d in enumerate(docs, 1)
    )


def _source_references(docs: list[Document]) -> list[dict[str, Any]]:
    return [
        {
            "source": d.metadata["source"],
            "title": d.metadata["title"],
            "source_id": d.metadata["source_id"],
            "score": d.metadata["score"],
        }
        for d in docs
    ]


def _unique_sources(refs: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(r["source"] for r in refs))


def _note_backup(ctx: AgentContext) -> RunnableLambda:
    """放在 chat_model 之后的透传环节：这次用了备用模型就记 llm_backup。"""

    def _note(msg: Any) -> Any:
        if (getattr(msg, "response_metadata", None) or {}).get("used_backup"):
            ctx.add_degraded("llm_backup")
        return msg

    return RunnableLambda(_note)


async def _stream_with_suffix(
    ctx: AgentContext, chain: Any, variables: dict[str, Any], suffix: str
) -> AsyncIterator[str]:
    """流式：逐块送出模型输出，结束后补上来源行。

    chain 是 prompt | chat_model；最后一块的 response_metadata 带 used_backup。"""
    async for chunk in chain.astream(variables):
        if (chunk.response_metadata or {}).get("used_backup"):
            ctx.add_degraded("llm_backup")
        if chunk.content:
            yield chunk.content
    if suffix:
        yield suffix


async def _generate(
    ctx: AgentContext,
    prompt: ChatPromptTemplate,
    variables: dict[str, Any],
    *,
    suffix: str,
    refs: list[dict[str, Any]],
    intent: str,
) -> HandlerResult:
    model = ctx.llm.chat_model(masker=ctx.masker)  # 主备切换、1/2/4 秒重试、占位符脱敏与还原都在这里面
    extras = {"fallback": False, "sources": refs}
    suggestions = SUGGESTIONS.get(intent, [])
    if ctx.stream:
        return HandlerResult(
            stream=_stream_with_suffix(ctx, prompt | model, variables, suffix),
            source_references=refs,
            suggestions=suggestions,
            extras=extras,
        )
    chain = prompt | model | _note_backup(ctx) | StrOutputParser()
    text = await chain.ainvoke(variables)
    return HandlerResult(text=text.strip() + suffix, source_references=refs, suggestions=suggestions, extras=extras)


async def _answer_knowledge(ctx: AgentContext, collection: CollectionName) -> HandlerResult:
    assert ctx.intent is not None  # noqa: S101
    retriever = KnowledgeRetriever(collection=collection, access_scopes=knowledge_scopes(ctx))
    resp = await _KnowledgeSearch().run(
        ToolRequest(
            tool_name="rag_search",
            parameters={"retriever": retriever, "query": ctx.intent.standalone_query or ctx.message},
            caller_agent=ctx.agent.name,
            trace_id=ctx.request.trace_id,
        )
    )
    ctx.tool_calls.append(resp.to_call_record("rag_search"))
    for reason in resp.degraded_reasons:
        ctx.add_degraded(reason)

    docs, result = resp.result if resp.ok else ([], None)
    if result is None or result.below_threshold or not docs:
        # FR-105：低于阈值（或检索失败）直接兜底，不调用 LLM，保证不出现知识库外的产品名或数字
        return HandlerResult(text=FALLBACK_TEXT, extras={"fallback": True, "sources": []})

    refs = _source_references(docs)
    suffix = "\n\n参考来源：" + "、".join(f"《{s}》" for s in _unique_sources(refs))
    if result.degraded:
        suffix += "（检索服务降级，结果来自关键词检索）"
    variables = {
        "references": _format_docs(docs),
        "history": history_as_messages(ctx.history),
        "question": ctx.message,
    }
    return await _generate(ctx, prompts.KNOWLEDGE_PROMPT, variables, suffix=suffix, refs=refs, intent=ctx.intent.name)


def _knowledge_node(collection: CollectionName):  # noqa: ANN202 - 返回 LangGraph 节点函数
    async def node(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
        return {"result": await _answer_knowledge(runtime.context.ctx, collection)}

    return node


# ---------------------------------------------------------------------------
# 闲聊、转人工、拒绝
# ---------------------------------------------------------------------------
async def chitchat(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    variables = {"history": history_as_messages(ctx.history, _CHITCHAT_HISTORY), "question": ctx.message}
    return {"result": await _generate(ctx, prompts.CHITCHAT_PROMPT, variables, suffix="", refs=[], intent="闲聊")}


async def handoff(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    return {
        "result": HandlerResult(
            text=HANDOFF_TEXT,
            extras={"fallback": False, "sources": [], "handoff": {"type": "contact", "hotline": "400-XXX-XXXX"}},
        )
    }


async def reject(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """业务办理（写操作）和不认识的意图：能力上限之外，一律拒绝。正常情况下授权节点已先拒绝，这里是第二道。"""
    raise ForbiddenError("不允许执行该操作")


# ---------------------------------------------------------------------------
# 只读数据查询（FR-109）
# ---------------------------------------------------------------------------
def target_customer(ctx: AgentContext) -> int | None:
    return ctx.request.customer_id or ctx.principal.customer_id


def _checked_target(ctx: AgentContext) -> int | None:
    target = target_customer(ctx)
    # 授权节点已经判过对象级；这里对"客户只能查本人"再复核一次，防止授权被绕开
    if ctx.principal.is_customer and target != ctx.principal.customer_id:
        raise ForbiddenError("不允许执行该操作")
    return target


async def holdings(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    target = _checked_target(ctx)
    if target is None:
        return {"result": HandlerResult(text=NEED_CUSTOMER_TEXT, extras={"fallback": False, "sources": []})}
    stmt = (
        select(FinHoldings, FinProduct)
        .outerjoin(FinProduct, FinProduct.id == FinHoldings.product_id)
        .where(FinHoldings.customer_id == target, FinHoldings.status == "持有中")
        .order_by(FinHoldings.id)
    )
    rows = (await ctx.db.execute(stmt)).all()
    # 明细放结构化字段 holdings（字段名与投顾 Agent 一致，金额、份额是字符串），前端渲染成表格和图表；
    # 正文只给汇总，避免和表格重复（归档里存的也是这句汇总）
    items = [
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
    return {
        "result": HandlerResult(
            text=text,
            suggestions=SUGGESTIONS["持仓查询"],
            extras={"fallback": False, "sources": [], "holdings": items},
        )
    }


async def transactions(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    target = _checked_target(ctx)
    if target is None:
        return {"result": HandlerResult(text=NEED_CUSTOMER_TEXT, extras={"fallback": False, "sources": []})}
    stmt = (
        select(FinTransaction, FinProduct)
        .outerjoin(FinProduct, FinProduct.id == FinTransaction.product_id)
        .where(FinTransaction.customer_id == target)
        .order_by(FinTransaction.trade_time.desc(), FinTransaction.id.desc())
        .limit(5)
    )
    rows = (await ctx.db.execute(stmt)).all()
    # 明细放结构化字段 transactions（字段同 API 2.7 交易进度，金额、份额是字符串），正文只给汇总
    items = [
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
    return {
        "result": HandlerResult(
            text=text,
            suggestions=SUGGESTIONS["交易进度"],
            extras={"fallback": False, "sources": [], "transactions": items},
        )
    }


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------
def suspicious_topic(message: str) -> str | None:
    """按话题关键词计数，每条消息最多计一次。"""
    if ("转账" in message or "转帐" in message) and any(x in message for x in ("限额", "额度", "上限", "限制")):
        return "转账限额"
    if any(x in message for x in ("拆分转账", "分笔转账", "分多笔转账", "分批转账")):
        return "拆分转账"
    if any(x in message for x in ("大额报告", "大额报送", "大额交易报告")) and any(
        x in message for x in ("规避", "避免", "绕过", "不被", "不用", "不报")
    ):
        return "规避大额报告"
    return None


async def record_suspicious(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    topic = suspicious_topic(ctx.message)
    customer_id = _checked_target(ctx)
    if not topic or customer_id is None:
        return {}
    redis = ctx.agent.memory.redis
    key = meta_key(ctx.request.session_id)
    count = await redis.hincrby(key, "suspicious_intent_count", 1)
    if count == 3:
        try:
            alert = await RiskEngine(ctx.db).record_suspicious_intent(customer_id, ctx.request.session_id, topic)
            await publish_event("suspicious_intent", "customer", SuspiciousIntentPayload(
                alert_id=alert.id, customer_id=customer_id, session_id=ctx.request.session_id,
                topic=topic, count=count,
            ))
        except Exception:  # noqa: BLE001 - 记录失败不改变客服回复，下次可重试
            await ctx.db.rollback()
            await redis.hincrby(key, "suspicious_intent_count", -1)
            logging.getLogger(__name__).exception("可疑意图记录失败")
    return {}


def route_by_intent(state: AgentGraphState) -> str:
    return INTENT_NODES.get(state["intent"].name, "reject")


def _with_suspicious_record(node):  # noqa: ANN001, ANN202
    async def wrapped(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
        try:
            await record_suspicious(state, runtime)
        except Exception:  # noqa: BLE001 - 留痕失败不能中断正常客服回复
            logging.getLogger(__name__).exception("可疑意图计数失败")
        return await node(state, runtime)

    return wrapped


def build_customer_handler_graph() -> StateGraph:
    """客服处理子图（未编译，骨架负责编译并挂到 handle 节点）。"""
    g = StateGraph(AgentGraphState, context_schema=AgentRun)
    g.add_node("faq", _with_suspicious_record(_knowledge_node("faq")))
    g.add_node("product", _with_suspicious_record(_knowledge_node("product")))
    g.add_node("policy", _with_suspicious_record(_knowledge_node("policy")))
    g.add_node("chitchat", _with_suspicious_record(chitchat))
    g.add_node("handoff", _with_suspicious_record(handoff))
    g.add_node("holdings", _with_suspicious_record(holdings))
    g.add_node("transactions", _with_suspicious_record(transactions))
    g.add_node("business", _with_suspicious_record(reject))
    g.add_node("reject", _with_suspicious_record(reject))
    nodes = [*INTENT_NODES.values(), "reject"]
    g.add_conditional_edges(START, route_by_intent, {n: n for n in nodes})
    for n in nodes:
        g.add_edge(n, END)
    return g
