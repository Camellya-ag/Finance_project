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

import asyncio
import re
from collections.abc import AsyncIterator
from typing import Any

from langchain_core.documents import Document
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert

from app.ai.agents.base import AgentContext, HandlerResult, history_as_messages
from app.ai.prompts import customer as prompts
from app.ai.rag.contract import ALL_SCOPES, PUBLIC_ONLY, CollectionName, RetrievalResult
from app.ai.rag.retrieval.langchain_retriever import KnowledgeRetriever
from app.ai.tools.base import BaseTool, Degraded, ToolRequest
from app.ai.workflows.base_graph import AgentGraphState, AgentRun
from app.core.exceptions import ForbiddenError
from app.core.security.policy import CustomerResource, authorize
from app.model.entities import CustomerHandoff, FinCustomerProfile, FinHoldings, FinProduct, FinTransaction
from app.service.events import publish_event  # noqa: F401 - 供旧事件测试替换发布端
from app.service.purchasable_filter import apply_constraints, parse_constraints, parse_level_eligibility

FALLBACK_TEXT = "抱歉，我暂时无法回答这个问题。建议您拨打客服热线 400-XXX-XXXX 咨询人工客服。"
HANDOFF_TEXT = "人工客服需要您主动联系，我这边无法为您转接。请拨打客服热线 400-XXX-XXXX，由人工客服为您处理。"
NEED_CUSTOMER_TEXT = "请先指定要查询的客户（请求里带上 customer_id），我再为您查询持仓或交易进度。"

KNOWLEDGE_INTENTS: dict[str, CollectionName] = {"产品咨询": "product", "政策解读": "policy", "FAQ": "faq"}
CUSTOMER_INTENTS = ("产品咨询", "政策解读", "FAQ", "闲聊", "转人工")  # FR-104 的 5 类
DATA_INTENTS = ("持仓查询", "交易进度", "可购产品", "风评查询")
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
    "可购产品": "purchasable",
    "风评查询": "risk_profile",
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
    "可购产品": ["我现在持有哪些产品？", "这款产品风险高吗？"],
    "风评查询": ["我能购买哪些产品？", "我的持仓情况怎么样？"],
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
            "doc_key": d.metadata.get("doc_key", ""),
            "version": d.metadata.get("version", ""),
            "access_scope": d.metadata.get("access_scope", "公开"),
        }
        for d in docs
    ]


def _unique_sources(refs: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(r["source"] for r in refs))


def _memory_section(ctx: AgentContext) -> str:
    """客户长期记忆分节（OQ-52）：recall 节点已把重排后的记忆放在 ctx.memory_block，
    这里只做包装；没有记忆时返回空串，提示词里就不出现这个分节。"""
    if not ctx.memory_block:
        return ""
    return f"【客户长期记忆】\n{ctx.memory_block}"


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
    check_fallback: bool = False,
) -> HandlerResult:
    # 记忆分节缺省为空串（OQ-52）：调用方不传 memory 时模板也能渲染，
    # 测试里用 SimpleNamespace 伪造的 ctx 没有 memory_block 属性，getattr 兜底。
    variables.setdefault("memory", _memory_section(ctx) if hasattr(ctx, "memory_block") else "")
    model = ctx.llm.chat_model(masker=ctx.masker)  # 主备切换、1/2/4 秒重试、占位符脱敏与还原都在这里面
    extras = {"fallback": False, "sources": refs}
    suggestions = SUGGESTIONS.get(intent, [])
    if ctx.stream and not check_fallback:
        return HandlerResult(
            stream=_stream_with_suffix(ctx, prompt | model, variables, suffix),
            source_references=refs,
            suggestions=suggestions,
            extras=extras,
        )
    if ctx.stream:
        # 知识回答先完整缓冲再判定，避免标记分块泄露；骨架随后按句发送正文。
        text = "".join([chunk async for chunk in _stream_with_suffix(ctx, prompt | model, variables, "")])
    else:
        chain = prompt | model | _note_backup(ctx) | StrOutputParser()
        text = await chain.ainvoke(variables)
    if check_fallback and prompts.FALLBACK_MARKER in text:
        return HandlerResult(text=FALLBACK_TEXT, extras={"fallback": True, "sources": []})
    if ctx.stream:
        async def buffered_sentences() -> AsyncIterator[str]:
            for sentence in re.findall(r"[^。！？!?\n]*[。！？!?\n]|[^。！？!?\n]+", text.strip()):
                yield sentence
            if suffix:
                yield suffix

        return HandlerResult(
            stream=buffered_sentences(), source_references=refs, suggestions=suggestions, extras=extras
        )
    return HandlerResult(text=text.strip() + suffix, source_references=refs, suggestions=suggestions, extras=extras)


async def _answer_knowledge(ctx: AgentContext, collection: CollectionName) -> HandlerResult:
    assert ctx.intent is not None  # noqa: S101
    query = ctx.intent.standalone_query or ctx.message
    scopes = knowledge_scopes(ctx)
    # 跨集合择优（验收修复 2026-12-09 第二轮）：通用概念题（私募准入、基金投顾等）常被分到
    # 产品咨询或政策解读，而答案实际在 FAQ 集合；三个集合的候选并行检索（各自用集合自己的
    # 阈值），按向量分数取最高的一组。只从命中的资料回答，仍满足 FR-105：不产生知识库外的内容。
    all_collections: tuple[CollectionName, ...] = (collection,) + tuple(
        c for c in ("faq", "product", "policy") if c != collection
    )

    async def search_one(coll: CollectionName) -> tuple[list[Document], RetrievalResult | None]:
        retriever = KnowledgeRetriever(collection=coll, access_scopes=scopes)
        resp = await _KnowledgeSearch().run(
            ToolRequest(
                tool_name="rag_search",
                parameters={"retriever": retriever, "query": query},
                caller_agent=ctx.agent.name,
                trace_id=ctx.request.trace_id,
            )
        )
        ctx.tool_calls.append(resp.to_call_record("rag_search"))
        for reason in resp.degraded_reasons:
            ctx.add_degraded(reason)
        if not resp.ok or resp.result is None:
            return [], None
        found_docs, found_result = resp.result
        return found_docs, found_result

    outcomes = await asyncio.gather(*(search_one(coll) for coll in all_collections))
    candidates: list[tuple[float, int, list[Document], RetrievalResult]] = []
    for order, (found_docs, found_result) in enumerate(outcomes):
        if found_result is None or found_result.below_threshold or not found_docs:
            continue
        # 关键词降级时 score 为 None，按 0 参与排序；同分保持集合声明顺序（主集合优先）
        top_score = found_docs[0].metadata.get("score")
        candidates.append((float(top_score) if top_score is not None else 0.0, order, found_docs, found_result))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    if not candidates:
        # FR-105：三个集合都低于阈值（或检索失败）直接兜底，不调用 LLM，
        # 保证不出现知识库外的产品名或数字
        return HandlerResult(text=FALLBACK_TEXT, extras={"fallback": True, "sources": []})
    _, _, docs, result = candidates[0]

    refs = _source_references(docs)
    suffix = "\n\n参考来源：" + "、".join(f"《{s}》" for s in _unique_sources(refs))
    if result.degraded:
        suffix += "（检索服务降级，结果来自关键词检索）"
    variables = {
        "references": _format_docs(docs),
        "history": history_as_messages(ctx.history),
        "question": ctx.message,
        "memory": _memory_section(ctx),
    }
    return await _generate(
        ctx, prompts.KNOWLEDGE_PROMPT, variables, suffix=suffix, refs=refs, intent=ctx.intent.name, check_fallback=True
    )


def _knowledge_node(collection: CollectionName):  # noqa: ANN202 - 返回 LangGraph 节点函数
    async def node(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
        return {"result": await _answer_knowledge(runtime.context.ctx, collection)}

    return node


# ---------------------------------------------------------------------------
# 闲聊、转人工、拒绝
# ---------------------------------------------------------------------------
async def chitchat(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    variables = {
        "history": history_as_messages(ctx.history, _CHITCHAT_HISTORY),
        "question": ctx.message,
        "memory": _memory_section(ctx),
    }
    return {"result": await _generate(ctx, prompts.CHITCHAT_PROMPT, variables, suffix="", refs=[], intent="闲聊")}


async def handoff(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    customer_id = ctx.principal.customer_id if ctx.principal.is_customer else ctx.request.customer_id
    if customer_id is None:
        return {"result": HandlerResult(text="请先选择需要人工服务的客户。")}
    await authorize(ctx.principal, "chat.customer", CustomerResource(customer_id), via_agent="customer", db=ctx.db)
    stmt = mysql_insert(CustomerHandoff).values(
        session_id=ctx.request.session_id, turn_no=ctx.turn_no, requester_id=ctx.principal.user_id,
        customer_id=customer_id, status="待处理",
    )
    await ctx.db.execute(stmt.on_duplicate_key_update(id=CustomerHandoff.id))
    existing = await ctx.db.scalar(select(CustomerHandoff).where(
        CustomerHandoff.session_id == ctx.request.session_id,
        CustomerHandoff.turn_no == ctx.turn_no,
    ))
    if existing is None or existing.requester_id != ctx.principal.user_id or existing.customer_id != customer_id:
        raise ForbiddenError("不允许执行该操作")
    await ctx.db.commit()
    return {
        "result": HandlerResult(
            text="已登记人工服务请求，当前待处理，尚未接通人工客服。您也可拨打客服热线 400-XXX-XXXX。",
            extras={"fallback": False, "sources": [], "handoff": {"id": existing.id, "status": existing.status}},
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


async def risk_profile(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """风评查询：本人（或员工代查的）风险测评数据——等级、分数、有效期。

    数据全部来自画像表服务端计算，不经 LLM 生成数字；风评缺失/过期如实说明。
    """
    from app.service.suitability import today_bj

    ctx = runtime.context.ctx
    target = _checked_target(ctx)
    if target is None:
        return {"result": HandlerResult(text=NEED_CUSTOMER_TEXT, extras={"fallback": False, "sources": []})}

    profile = (
        await ctx.db.execute(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == target))
    ).scalar_one_or_none()
    if profile is None or not profile.risk_level_code:
        text = "您还没有完成风险测评。请先完成风险测评问卷，之后我就能告诉您测评结果和有效期了。"
        return {
            "result": HandlerResult(
                text=text, suggestions=SUGGESTIONS["风评查询"],
                extras={"fallback": False, "sources": [], "risk_profile": None},
            )
        }

    valid_until = profile.assessment_valid_until
    expired = valid_until is not None and valid_until < today_bj()
    item = {
        "risk_level": profile.risk_level,
        "risk_level_code": profile.risk_level_code,
        "risk_score": profile.risk_score,
        "assessment_valid_until": valid_until.isoformat() if valid_until else None,
        "expired": expired,
    }
    parts = [f"您的风险测评结果为 {profile.risk_level or ''}（{profile.risk_level_code}）"]
    if profile.risk_score is not None:
        parts[0] += f"，测评得分 {profile.risk_score} 分"
    parts[0] += "。"
    if valid_until is None:
        parts.append("有效期未记录，建议联系客户经理核实。")
    elif expired:
        parts.append(f"测评已于 {valid_until.isoformat()} 过期，需要重新完成风险测评后才能继续交易。")
    else:
        parts.append(f"测评有效期至 {valid_until.isoformat()}。")
    if profile.need_manual_review:
        parts.append("该测评当前处于人工复核中，结果以复核后为准。")
    return {
        "result": HandlerResult(
            text="".join(parts),
            suggestions=SUGGESTIONS["风评查询"],
            extras={"fallback": False, "sources": [], "risk_profile": item},
        )
    }


async def _answer_level_eligibility(ctx: Any, target: int, asked_level: str) -> HandlerResult:
    """风险等级资格判断题的回答（OQ-55 追加）："R4 的产品我能买吗"是判断题。

    能/不能与依据全部由服务端数据算出：客户风评等级、矩阵允许上限（含收入资产压低、
    年龄熔断、风评过期）走 SuitabilityService.effective_max_level，与下单判定同一份矩阵逻辑。
    """
    from app.model.enums import risk_rank
    from app.service.suitability import ReasonCode, SuitabilityService

    verdict = await SuitabilityService.effective_max_level(target, ctx.db)
    customer_level = verdict.get("customer_level")
    max_level = verdict.get("max_level")
    extras = {
        "fallback": False,
        "sources": [],
        "eligibility": {
            "asked_level": asked_level,
            "customer_level": customer_level,
            "max_level": max_level,
        },
    }

    # 称谓口径：客户本人问用"您"，员工代查用"该客户"——与持仓查询等数据意图的统一口吻一致
    self_view = bool(ctx.principal.is_customer)
    you = "您" if self_view else "该客户"
    your = "您的" if self_view else "该客户的"

    if max_level is None:
        reason = verdict.get("reason")
        if reason == ReasonCode.ASSESSMENT_MISSING:
            text = f"{you}还没有完成风险测评，暂时无法判断能购买哪些风险等级的产品。请先完成风险测评问卷。"
        elif reason == ReasonCode.ASSESSMENT_EXPIRED:
            text = f"{your}风险测评已过期，暂时无法购买任何产品。请重新完成风险测评后再试。"
        else:
            text = f"{your}账户当前需要人工审核，暂时无法线上判断可购买的产品等级，请联系客户经理。"
        return HandlerResult(text=text, suggestions=SUGGESTIONS["可购产品"], extras=extras)

    can_buy = risk_rank(asked_level) <= risk_rank(max_level)
    level_text = customer_level or "未知"
    matrix_max = verdict.get("matrix_max") or max_level
    range_text = "R1" if max_level == "R1" else f"R1 至 {max_level}"
    if can_buy:
        text = (
            f"可以。{your}风险测评为 {level_text}，按照适当性规则可购买 {range_text} 风险等级的产品，"
            f"{asked_level} 在可购买范围内。"
        )
    else:
        text = (
            f"不可以。{your}风险测评为 {level_text}，按照适当性规则最高可购买 {max_level} 风险等级的产品，"
            f"{asked_level} 超出了可购买范围。"
        )
    if verdict.get("reason") == ReasonCode.INCOME_ASSET_LIMIT and matrix_max != max_level:
        text += f"（注：按测评等级本来可到 {matrix_max}，因收入与资产情况上限调整为 {max_level}。）"
    text += "如需调整风险测评结果或了解详情，请联系理财顾问或客户经理。"
    return HandlerResult(text=text, suggestions=SUGGESTIONS["可购产品"], extras=extras)


async def purchasable(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """可购产品：按客户风评等级过滤在售产品，已持有的打标。不走知识库，产品名、数字全部由服务端算出。

    适当性判定只调 SuitabilityService（filter_suitable 内部逐只走同一个 check，没有第二份等级比较）；
    风评缺失/过期、年龄熔断时所有产品都过不了，统一按风评口径提示，不列任何产品。

    用户约束（2026-12-08）：类型/起投金额/期限/风险等级上限在适当性结果之上再过滤，
    "费率低"是排序语义。解析是纯规则（app/service/purchasable_filter.py），不进 LLM、不拼 SQL。
    """
    from app.service.suitability import SuitabilityService, today_bj

    ctx = runtime.context.ctx
    target = _checked_target(ctx)
    if target is None:
        return {"result": HandlerResult(text=NEED_CUSTOMER_TEXT, extras={"fallback": False, "sources": []})}

    # 资格判断题（OQ-55 追加）：「R4 风险等级的产品我能买吗」要判断式回答，不是清单。
    # 等级上限与客户画像全部走 SuitabilityService 同一份矩阵逻辑，不复制规则。
    asked_level = parse_level_eligibility(ctx.message)
    if asked_level is not None:
        return {"result": await _answer_level_eligibility(ctx, target, asked_level)}

    constraints = parse_constraints(ctx.message)

    products = (
        await ctx.db.scalars(
            select(FinProduct).where(FinProduct.status == "在售").order_by(FinProduct.risk_level, FinProduct.id)
        )
    ).all()
    suitable_ids = set(await SuitabilityService.filter_suitable(target, [p.id for p in products], ctx.db))
    # 风评缺失/过期或年龄熔断时 filter_suitable 全部不过；此时给口径提示而不是空列表
    if products and not suitable_ids:
        profile = (
            await ctx.db.execute(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == target))
        ).scalar_one_or_none()
        no_valid = (
            profile is None
            or not profile.risk_level_code
            or profile.assessment_valid_until is None
        )
        expired = (
            not no_valid
            and profile.assessment_valid_until is not None
            and profile.assessment_valid_until < today_bj()
        )
        if no_valid:
            text = "您还没有完成风险测评，暂时无法列出可购买的产品。请先完成风险测评，我会根据您的风险等级筛选。"
        elif expired:
            text = "您的风险测评已过期，暂时无法列出可购买的产品。请重新完成风险测评后再查询。"
        else:
            text = "根据您当前的风险测评结果和适当性规则，暂无可购买的在售产品。您可以联系客户经理了解详情。"
        return {
            "result": HandlerResult(
                text=text,
                suggestions=SUGGESTIONS["可购产品"],
                extras={"fallback": False, "sources": [], "purchasable": []},
            )
        }

    # 已持有标记：只看"持有中"的持仓
    held_ids = set(
        (await ctx.db.scalars(
            select(FinHoldings.product_id).where(FinHoldings.customer_id == target, FinHoldings.status == "持有中")
        )).all()
    )
    # 适当性过的产品再按用户约束过滤；约束是纯叠加条件，不影响适当性本身的口径
    suitable_products = [p for p in products if p.id in suitable_ids]
    filtered = apply_constraints(suitable_products, constraints) if not constraints.empty else suitable_products

    if not constraints.empty and suitable_products and not filtered:
        text = (
            f"按您的要求（{constraints.describe()}），在您当前可购买的产品里没有符合条件的在售产品。"
            "可以适当放宽条件，或联系您的理财顾问了解更多。"
        )
        return {
            "result": HandlerResult(
                text=text,
                suggestions=SUGGESTIONS["可购产品"],
                extras={"fallback": False, "sources": [], "purchasable": [], "constraints": constraints.describe()},
            )
        }

    items = [
        {
            "product_id": p.id,
            "product_code": p.product_code,
            "product_name": p.product_name,
            "product_type": p.product_type,
            "risk_level": p.risk_level,
            "min_amount": str(p.min_amount),
            "term_days": p.term_days,
            "purchase_fee_rate": str(p.purchase_fee_rate),
            "expected_return": None if p.expected_return is None else str(p.expected_return),
            "held": p.id in held_ids,
        }
        for p in filtered
    ]
    held_count = sum(1 for item in items if item["held"])
    levels = sorted({item["risk_level"] for item in items})
    if constraints.empty:
        text = (
            f"根据您的风险测评结果，您当前可购买的在售产品共 {len(items)} 只"
            f"（{levels[0]} 至 {levels[-1]}），按风险等级从低到高排列，明细见下表。"
        )
    else:
        sort_note = "，已按申购费率从低到高排序" if constraints.fee_low_sort else ""
        text = (
            f"按您的要求（{constraints.describe()}），您当前可购买的在售产品共 {len(items)} 只"
            f"{sort_note}，明细见下表。"
        )
    if held_count:
        text += f"其中 {held_count} 只您已持有，已在表中标注。"
    text += "如需办理申购，请联系您的理财顾问或客户经理。"
    return {
        "result": HandlerResult(
            text=text,
            suggestions=SUGGESTIONS["可购产品"],
            extras={"fallback": False, "sources": [], "purchasable": items,
                    "constraints": constraints.describe() or None},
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
    """兼容已有事件测试，计数由客服分类阶段执行。"""
    ctx = runtime.context.ctx
    await ctx.agent._record_suspicious(ctx)
    return {}


def route_by_intent(state: AgentGraphState) -> str:
    return INTENT_NODES.get(state["intent"].name, "reject")


def build_customer_handler_graph() -> StateGraph:
    """客服处理子图（未编译，骨架负责编译并挂到 handle 节点）。"""
    g = StateGraph(AgentGraphState, context_schema=AgentRun)
    g.add_node("faq", _knowledge_node("faq"))
    g.add_node("product", _knowledge_node("product"))
    g.add_node("policy", _knowledge_node("policy"))
    g.add_node("chitchat", chitchat)
    g.add_node("handoff", handoff)
    g.add_node("holdings", holdings)
    g.add_node("transactions", transactions)
    g.add_node("purchasable", purchasable)
    g.add_node("risk_profile", risk_profile)
    g.add_node("business", reject)
    g.add_node("reject", reject)
    nodes = [*INTENT_NODES.values(), "reject"]
    g.add_conditional_edges(START, route_by_intent, {n: n for n in nodes})
    for n in nodes:
        g.add_edge(n, END)
    return g
