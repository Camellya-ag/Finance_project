"""投顾 Agent 的处理子图（OQ-39，架构 3.2、4.1、4.8）。

挂在骨架图的 handle 处（AdvisorAgent.build_handler_graph），进来时意图分类、低置信追问、
请求级授权（policy.authorize，含请求里 customer_id 的对象级判定）都已由骨架完成。节点与条件边：

    START ─┬─ 对比分析 ──────────────────────────────→ compare ──┐
           ├─ 机制解释 ──→ mechanism ──→ END（直接产出回复，不走 generate）
           ├─ 产品推荐 / 持仓分析 / 资产配置 → resolve_customer ─┤
           └─ 其他意图 → reject（ForbiddenError，失败即关闭）    │
    resolve_customer ─┬─ 缺客户或同名 → END（直接提示）           │
                      └─ 按意图 → recommend / holdings / allocation
    recommend / holdings / allocation / compare ─┬─ 已有直接回复（不能推荐、没有持仓等）→ END
                                                 └─ 否则 → generate → END

- resolve_customer：目标客户取请求里的 customer_id（骨架已授权）；没有就从问题里认姓名，
  recognize_entities 对每位点到的客户调用 policy.authorize，全部不在名下抛 403。
- recommend：只调用 app/service/recommendation.recommend（内部 SuitabilityService.filter_suitable），
  结果原样放进 recommendations、reasoning、risk_alert_notice；风评过期、缺失、熔断时（BusinessError）不出推荐。
  这里不做任何等级比较。
- holdings：MySQL 持仓 + 图谱工具（graph_industry_distribution、graph_customer_holdings）。图谱工具经
  langchain_adapter.as_structured_tool 调用，customer_id 用 bound_params 固定为上一步确定的已授权客户，
  给 LLM 的参数 schema 里没有 customer_id，传进来的同名参数也被覆盖。
- allocation：按画像风险等级取 weights.yaml 的比例，对比当前持仓。
- compare：GraphRAG（实体识别 → 多跳查询 → 与向量检索融合排序）。问题里点到的每位客户都在
  recognize_entities 里逐个过 policy.authorize；请求里指定的客户已由骨架授权。
- generate：ChatPromptTemplate | ctx.llm.chat_model()（LCEL），流式时逐块产出。事实都在提示词里，LLM 只组织语言；
  送出前客户姓名、证件、手机、银行卡换成占位符（chat_model 内部的 PlaceholderMasker）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from sqlalchemy import func, select

from app.ai.agents.base import AgentContext, HandlerResult, history_as_messages
from app.ai.prompts import advisor as prompts
from app.ai.tools.base import ToolRequest
from app.ai.tools.graph_tools import (
    GraphCustomerHoldingsTool,
    GraphIndustryDistributionTool,
    GraphQueryTool,
    graph_unavailable,
)
from app.ai.tools.langchain_adapter import as_structured_tool
from app.ai.workflows.base_graph import AgentGraphState, AgentRun
from app.core.exceptions import BusinessError, ForbiddenError
from app.core.security.policy import CustomerResource, authorize
from app.model.entities import FinCustomerProfile, FinHoldings, FinProduct, SysUser
from app.service.graph_rag import (
    GRAPH_UNAVAILABLE_NOTICE,
    GRAPH_VIEW_PERMISSION,
    CustomerEntity,
    Entities,
    GraphRAG,
    format_evidence,
    recognize_entities,
)
from app.service.ranking import get_weights
from app.service.recommendation import GRAPH_DEGRADED_NOTE, preferred_levels_from_text, recommend
from app.service.suitability import today_bj

if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage
    from langchain_core.tools import StructuredTool

    from app.ai.tools.neo4j_tool import Neo4jClient

AGENT_NAME = "advisor"
HISTORY_MESSAGES = 4  # 分类与生成都带最近 4 条上文
INTENTS = ("产品推荐", "持仓分析", "资产配置", "对比分析")  # FR-407 的 4 类
INTENT_MECHANISM = "机制解释"  # 验收修复 2026-12-09：系统机制问答（检索融合、推荐依据、记忆）
_NEEDS_CUSTOMER = {"产品推荐": "recommend", "持仓分析": "holdings", "资产配置": "allocation"}

DIST_TOOL = "graph_industry_distribution"
HOLDINGS_TOOL = "graph_customer_holdings"
_TOOL_OK = ("success", "degraded")
_TOOL_DOWN = ("error", "timeout")

# 机制解释里"记忆类"问题的判定词（命中才追加查真实长期记忆）
_MEMORY_KEYWORDS = ("记忆", "记得", "偏好", "上次", "之前说过", "记过")

SUGGESTIONS = {
    "产品推荐": ["帮我分析一下该客户的持仓", "该客户的资产配置比例怎么建议？"],
    "持仓分析": ["该客户适合推荐什么产品？", "该客户的资产配置比例怎么建议？"],
    "资产配置": ["该客户适合推荐什么产品？", "该客户的持仓集中在哪些行业？"],
    "对比分析": ["某基金经理还管理哪些产品？", "两位客户有什么共同持仓？"],
    "机制解释": ["你推荐产品时参考了客户哪些信息？", "你还记得这位客户之前说过的偏好吗？"],
}


@dataclass
class AnswerDraft:
    """事实节点交给 generate 的材料：用哪个提示词、填什么事实、哪些姓名要换占位符、返回体专有字段。"""

    intent: str
    prompt_vars: dict[str, str]
    names: list[str]
    extras: dict[str, Any]
    refs: list[dict[str, Any]] = field(default_factory=list)


class AdvisorState(AgentGraphState, total=False):
    customer_id: int  # resolve_customer 确定的已授权客户
    answer: AnswerDraft  # 事实节点的产出；直接回复时不写，改写 result


# ---------------------------------------------------------------------------
# LLM（LCEL）
# ---------------------------------------------------------------------------
def _note_backup(ctx: AgentContext, msg: BaseMessage) -> None:
    if msg.response_metadata.get("used_backup"):
        ctx.add_degraded("llm_backup")


def _text(msg: BaseMessage) -> str:
    return msg.content if isinstance(msg.content, str) else msg.text


async def invoke_json(
    ctx: AgentContext, prompt: ChatPromptTemplate, inputs: dict[str, Any], names: list[str]
) -> dict[str, Any]:
    """prompt | chat_model(json_mode=True)，结果按 JSON 对象解析；解析不出抛 ValueError（OutputParserException）。"""
    model = ctx.llm.chat_model(masker=ctx.masker, customer_names=names, json_mode=True)
    msg = await (prompt | model).ainvoke(inputs)
    _note_backup(ctx, msg)
    data = JsonOutputParser().invoke(msg)
    if not isinstance(data, dict):
        raise ValueError("LLM 返回的不是 JSON 对象")
    return data


async def _stream_text(ctx: AgentContext, chain: Any, inputs: dict[str, Any]) -> AsyncIterator[str]:
    async for chunk in chain.astream(inputs):
        _note_backup(ctx, chunk)
        text = _text(chunk)
        if text:
            yield text


def history(ctx: AgentContext) -> list[dict[str, str]]:
    return history_as_messages(ctx.history, HISTORY_MESSAGES)


# ---------------------------------------------------------------------------
# 数据
# ---------------------------------------------------------------------------
def _graph_client(ctx: AgentContext) -> Neo4jClient | None:
    return getattr(ctx.agent, "graph_client", None)


async def customer_names(ctx: AgentContext) -> list[str]:
    """本轮消息和近几条上文里出现的客户姓名，送 LLM 前换成 <CUST_n>（架构 4.10）；再加上请求指定的客户。"""
    if ctx.intent is not None and "names" in ctx.intent.data:
        names = list(ctx.intent.data["names"])
    else:
        text = " ".join([ctx.message, *(m["content"] for m in history(ctx))])
        stmt = (
            select(SysUser.real_name)
            .where(SysUser.user_type == "CUSTOMER", func.locate(SysUser.real_name, text) > 0)
            .distinct()
            .limit(50)
        )
        names = [n for n in (await ctx.db.scalars(stmt)).all() if n and len(n) >= 2]
    if ctx.request.customer_id is not None:
        real = await ctx.db.scalar(select(SysUser.real_name).where(SysUser.id == ctx.request.customer_id))
        if real and len(real) >= 2 and real not in names:
            names.append(real)
    return sorted(set(names))


async def _customer_label(ctx: AgentContext, customer_id: int) -> tuple[str, list[str]]:
    real = await ctx.db.scalar(select(SysUser.real_name).where(SysUser.id == customer_id))
    label = real or f"客户{customer_id}"
    return label, sorted({*await customer_names(ctx), *([real] if real and len(real) >= 2 else [])})


async def _profile(ctx: AgentContext, customer_id: int) -> FinCustomerProfile | None:
    return (
        await ctx.db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id))
    ).first()


def _risk_text(profile: FinCustomerProfile | None) -> str:
    if profile is None or not profile.risk_level_code:
        return "未评估"
    return f"{profile.risk_level or ''}（{profile.risk_level_code}）"


def _memory_var(ctx: AgentContext) -> str:
    """客户长期记忆分节（OQ-52）：recall 节点已按"被咨询客户"召回重排好的记忆，
    没有时返回空串，提示词里不出现这个分节。"""
    if not ctx.memory_block:
        return ""
    return f"【客户长期记忆】\n{ctx.memory_block}"


async def _holdings_rows(ctx: AgentContext, customer_id: int):
    stmt = (
        select(FinHoldings, FinProduct)
        .join(FinProduct, FinProduct.id == FinHoldings.product_id)
        .where(FinHoldings.customer_id == customer_id, FinHoldings.status == "持有中")
        .order_by(FinHoldings.current_value.desc(), FinHoldings.id)
    )
    return (await ctx.db.execute(stmt)).all()


def _fmt_money(v: Any) -> str:
    return "-" if v is None else f"{Decimal(str(v)):,.2f}"


def holdings_tools(ctx: AgentContext, customer_id: int) -> dict[str, StructuredTool]:
    """持仓分析用的两个图谱工具。customer_id 用 bound_params 固定为已授权客户：
    给 LLM 的 schema 里没有这个参数，任何调用方（包括 LLM 给出的 tool_call）传进来的同名值都被覆盖。"""
    client = _graph_client(ctx)
    tools = (GraphIndustryDistributionTool(client), GraphCustomerHoldingsTool(client))
    return {
        t.name: as_structured_tool(
            t,
            caller_agent=AGENT_NAME,
            trace_id=ctx.request.trace_id,
            bound_params={"customer_id": customer_id},
            call_records=ctx.tool_calls,
        )
        for t in tools
    }


# ---------------------------------------------------------------------------
# 节点
# ---------------------------------------------------------------------------
def route_entry(state: AdvisorState) -> Literal["resolve_customer", "compare", "mechanism", "reject"]:
    name = state["intent"].name
    if name == "对比分析":
        return "compare"
    if name == INTENT_MECHANISM:
        return "mechanism"
    if name in _NEEDS_CUSTOMER:
        return "resolve_customer"
    return "reject"


async def reject(state: AdvisorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    raise ForbiddenError("不允许执行该操作")  # 不认识的意图：失败即关闭


async def resolve_customer(state: AdvisorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """要分析的客户：请求里的 customer_id 优先（骨架已授权）；没有就从问题里认姓名（逐个授权）。"""
    ctx = runtime.context.ctx
    if ctx.request.customer_id is not None:
        return {"customer_id": ctx.request.customer_id}
    entities = await recognize_entities(
        ctx.db,
        ctx.message,
        principal=ctx.principal,
        via_agent=AGENT_NAME,
        client=_graph_client(ctx),
        degraded=ctx.degraded,
    )
    if entities.ambiguous:
        name = next(iter(entities.ambiguous))
        return {"result": HandlerResult(text=prompts.AMBIGUOUS_TEXT.format(name=name))}
    if len(entities.customers) == 1:
        return {"customer_id": entities.customers[0].id}
    return {"result": HandlerResult(text=prompts.NEED_CUSTOMER_TEXT)}


def route_after_resolve(state: AdvisorState) -> Literal["recommend", "holdings", "allocation", "done"]:
    if state.get("result") is not None:
        return "done"
    return _NEEDS_CUSTOMER[state["intent"].name]  # type: ignore[return-value]


async def recommend_node(state: AdvisorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    cid = state["customer_id"]
    extras: dict[str, Any] = {"recommendations": [], "reasoning": "", "risk_alert_notice": None}
    try:
        rec = await recommend(
            ctx.db, cid, client=_graph_client(ctx), trace_id=ctx.request.trace_id,
            preferred_levels=preferred_levels_from_text(ctx.message),
        )
    except BusinessError as exc:
        # 1005：风评过期、缺失、年龄熔断等，不出推荐（FR-209）。原因码放进返回体，便于前端展示
        reason = exc.data.get("reason_code") if isinstance(exc.data, dict) else None
        extras["reason_code"] = reason
        extras["reasoning"] = f"适当性校验未通过，不生成推荐（{reason}）"
        return {"result": HandlerResult(text=prompts.NOT_RECOMMENDABLE_TEXT.format(message=exc.message), extras=extras)}
    notice = rec.risk_alert_notice
    ctx.tool_calls.extend(rec.tool_calls)
    for reason in rec.degraded:
        ctx.add_degraded(reason)
    extras.update(
        recommendations=[r.to_dict() for r in rec.recommendations],
        reasoning=rec.reasoning,
        risk_alert_notice=notice,
        rule_version=rec.rule_version,
    )
    if not rec.recommendations:
        text = rec.shortage_note or "当前没有可推荐的产品。"
        return {"result": HandlerResult(text=text + ("\n\n" + notice if notice else ""), extras=extras)}

    # 先由推荐服务完成适当性过滤，再按同一产品的文档相关度与图谱事实相关度融合。
    from app.service.graph_rag import GraphRAGResult, ProductEntity

    name = await ctx.db.scalar(select(SysUser.real_name).where(SysUser.id == cid))
    entities = Entities(
        customers=[CustomerEntity(cid, name or f"客户{cid}")],
        products=[ProductEntity(r.product_id, r.product_code, r.product_name) for r in rec.recommendations],
    )
    rag = GraphRAG(_graph_client(ctx))
    # 查询里带上候选产品名：用户只说"推荐稳健型产品"时，纯语义查询不一定命中产品切片，
    # 会让三款候选的 vector_score 全为 0、融合分退化成同一个图谱分。带上完整产品名后，
    # 每个候选按自己的文档相关度参与融合，排序才有区分度。
    retrieval_query = " ".join([ctx.message, *(r.product_name for r in rec.recommendations)])
    fused = await rag.retrieve_for_entities(retrieval_query, GraphRAGResult(entities=entities, evidence=[]),
                                            trace_id=ctx.request.trace_id)
    ctx.tool_calls.extend(fused.tool_calls)
    for reason in fused.degraded:
        ctx.add_degraded(reason)
    weights = rag.weights
    scored = []
    for recommendation in rec.recommendations:
        vector_score = max((e.ref.get("vector_score", 0.0) for e in fused.all_evidence
                            if recommendation.product_id in e.ref.get("matched_product_ids", [])), default=0.0)
        graph_score = max((e.relevance for e in fused.all_evidence if e.source == "graph"
                           and e.ref.get("product_id") == recommendation.product_id), default=0.0)
        graph_score = max(graph_score, max((e.ref.get("product_graph_scores", {}).get(recommendation.product_id, 0.0)
                                          for e in fused.all_evidence), default=0.0))
        value = recommendation.to_dict()
        value.update(vector_score=vector_score, graph_score=graph_score,
                     fusion_score=weights.vector_weight * vector_score + weights.graph_weight * graph_score,
                     vector_matched=any(recommendation.product_id in e.ref.get("matched_product_ids", [])
                                        and e.ref.get("vector_score", 0.0) > 0 for e in fused.all_evidence),
                     graph_matched=any(e.source == "graph" and e.ref.get("product_id") == recommendation.product_id
                                       for e in fused.all_evidence))
        scored.append(value)
    scored.sort(key=lambda value: -value["fusion_score"])
    extras["recommendations"] = scored

    notes = [n for n in (rec.shortage_note, notice) if n]
    if "neo4j" in rec.degraded:
        notes.append(GRAPH_DEGRADED_NOTE)
    lines = []
    original = {r.product_id: r for r in rec.recommendations}
    for i, item in enumerate(scored, 1):
        r = original[item["product_id"]]
        lines.append(
            f"{i}. {r.product_name}（{r.risk_level}），预期收益 {r.expected_return or '-'}%，"
            f"融合评分 {item['fusion_score']:.3f}"
        )
        lines.extend(f"   理由：{x.text}" for x in r.reasons)
    label, names = await _customer_label(ctx, cid)
    profile = await _profile(ctx, cid)
    prompt_vars = {
        "customer": label,
        "risk_level": _risk_text(profile),
        "extra": "说明：" + "；".join(notes) if notes else "",
        "recommendations": "\n".join(lines),
        "memory": _memory_var(ctx),
    }
    return {"answer": AnswerDraft("产品推荐", prompt_vars, names, extras)}


async def holdings_node(state: AdvisorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    cid = state["customer_id"]
    rows = await _holdings_rows(ctx, cid)
    extras: dict[str, Any] = {"holdings": [], "industry_distribution": [], "markets": []}
    if not rows:
        return {"result": HandlerResult(text=prompts.NO_HOLDINGS_TEXT, extras=extras)}

    total = sum((h.current_value for h, _ in rows), Decimal(0))
    extras["holdings"] = [
        {
            "product_id": p.id,
            "product_name": p.product_name,
            "product_type": p.product_type,
            "risk_level": p.risk_level,
            "current_value": str(h.current_value),
            "profit_loss": str(h.profit_loss),
        }
        for h, p in rows
    ]
    holding_lines = [
        f"- {p.product_name}（{p.product_type}，{p.risk_level}）：市值 {_fmt_money(h.current_value)} 元，"
        f"盈亏 {_fmt_money(h.profit_loss)} 元"
        for h, p in rows
    ]
    holding_lines.append(f"合计市值 {_fmt_money(total)} 元，共 {len(rows)} 款产品")
    if total > 0:
        risk_mix: dict[str, Decimal] = {}
        for h, p in rows:
            risk_mix[p.risk_level] = risk_mix.get(p.risk_level, Decimal(0)) + h.current_value
        holding_lines.append(
            "按风险等级的市值占比：" + "，".join(f"{k} {v / total * 100:.2f}%" for k, v in sorted(risk_mix.items()))
        )

    notice = "无"
    industry_text = ""
    tools = holdings_tools(ctx, cid)
    dist = await tools[DIST_TOOL].ainvoke({})
    if dist["status"] in _TOOL_DOWN:
        # 适配层的返回不带异常类型：图谱工具失败一律按"图谱不可用"处理，不当作"没有行业信息"
        ctx.add_degraded("neo4j")
        notice = GRAPH_UNAVAILABLE_NOTICE
    elif dist["status"] in _TOOL_OK and dist["result"]:
        extras["industry_distribution"] = dist["result"]
        industry_text = "行业分布（按市值乘行业权重，合计 100%）：\n" + "\n".join(
            f"- {d['industry']}：{d['ratio']:.2f}%" for d in dist["result"]
        )
        mk = await tools[HOLDINGS_TOOL].ainvoke({})
        if mk["status"] in _TOOL_OK and mk["result"]:
            markets = list(dict.fromkeys(i["market"] for h in mk["result"] for i in h["industries"] if i["market"]))
            extras["markets"] = markets
            if markets:
                industry_text += "\n持仓穿透到的市场：" + "、".join(markets)
    else:
        industry_text = "该客户持仓没有行业信息。"

    label, names = await _customer_label(ctx, cid)
    profile = await _profile(ctx, cid)
    prompt_vars = {
        "customer": label,
        "risk_level": _risk_text(profile),
        "holdings": "\n".join(holding_lines),
        "industry": industry_text,
        "notice": notice,
        "memory": _memory_var(ctx),
    }
    return {"answer": AnswerDraft("持仓分析", prompt_vars, names, extras)}


async def allocation_node(state: AdvisorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """资产配置（FR-408 简版）。"""
    ctx = runtime.context.ctx
    cid = state["customer_id"]
    profile = await _profile(ctx, cid)
    extras: dict[str, Any] = {"allocation": None}
    if profile is None or not profile.risk_level_code:
        return {"result": HandlerResult(text=prompts.NO_PROFILE_TEXT, extras=extras)}
    ratios = get_weights().allocation[profile.risk_level_code]
    extras["allocation"] = {"risk_level_code": profile.risk_level_code, "ratios": ratios}

    rows = await _holdings_rows(ctx, cid)
    total = sum((h.current_value for h, _ in rows), Decimal(0))
    if rows and total > 0:
        by_type: dict[str, Decimal] = {}
        for h, p in rows:
            by_type[p.product_type] = by_type.get(p.product_type, Decimal(0)) + h.current_value
        current = "按产品类型的市值占比：" + "，".join(
            f"{k} {v / total * 100:.2f}%" for k, v in sorted(by_type.items(), key=lambda x: -x[1])
        )
    else:
        current = "暂无持仓"
    notes = ""
    if profile.assessment_valid_until is not None and profile.assessment_valid_until < today_bj():
        notes = "；注意：客户的风险测评已过期，以下比例仅供参考，请先重新测评"
    label, names = await _customer_label(ctx, cid)
    prompt_vars = {
        "customer": label,
        "risk_level": _risk_text(profile) + notes,
        "allocation": "\n".join(f"- {k} {v}%" for k, v in ratios.items()),
        "current": current,
        "memory": _memory_var(ctx),
    }
    return {"answer": AnswerDraft("资产配置", prompt_vars, names, extras)}


async def compare_node(state: AdvisorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """对比分析（GraphRAG）。问题里点到的客户由 recognize_entities 逐个过 policy.authorize。"""
    ctx = runtime.context.ctx
    req_cid = ctx.request.customer_id
    rag = GraphRAG(_graph_client(ctx))
    result = await rag.retrieve(
        ctx.db,
        ctx.message,
        hint_customer_ids=(req_cid,) if req_cid is not None else (),
        principal=ctx.principal,
        via_agent=AGENT_NAME,
        trace_id=ctx.request.trace_id,
    )
    entities: Entities = result.entities
    # 指代解析（验收修复 2026-12-09，题 10）："这位客户和哪些客户有共同持仓"这类问题没有点名，
    # 而请求里带了 customer_id（骨架已授权）。此时"这位/该/当前客户"就是请求指定的客户，
    # 补进实体后重新取证，否则实体为空直接答"没有识别到"属于答非所问。
    deictic = re.search(r"(这位|该|此|当前|这个)客户", ctx.message)
    if req_cid is not None and deictic and req_cid not in {c.id for c in entities.customers}:
        name = await ctx.db.scalar(select(SysUser.real_name).where(SysUser.id == req_cid))
        entities.customers.insert(0, CustomerEntity(req_cid, name or f"客户{req_cid}"))
        result = await rag.retrieve_for_entities(ctx.message, result, trace_id=ctx.request.trace_id)
    # 请求里指定了客户（骨架已授权）、问题里又点了另一位（已逐个授权）：两人一起对比（共同持仓）
    elif req_cid is not None and len(entities.customers) == 1 and entities.customers[0].id != req_cid:
        name = await ctx.db.scalar(select(SysUser.real_name).where(SysUser.id == req_cid))
        entities.customers.insert(0, CustomerEntity(req_cid, name or f"客户{req_cid}"))
        result = await rag.retrieve_for_entities(ctx.message, result, trace_id=ctx.request.trace_id)
    ctx.tool_calls.extend(result.tool_calls)
    for reason in result.degraded:
        ctx.add_degraded(reason)
    co_holder_evidence: list[str] = []
    co_holder_names: list[str] = []
    # "和哪些客户有共同持仓"是单客户对多人的图谱交集问题：查出共同持仓的对方客户，
    # 逐个过对象级授权（不在名下的不出现，不泄露任何信息），姓名从 MySQL 取（图谱里已脱敏）。
    co_holder_intent = re.search(r"(哪些客户|谁|还有谁)", ctx.message) and re.search(r"共同(持仓|持有)", ctx.message)
    if co_holder_intent and len(entities.customers) == 1:
        target = entities.customers[0]
        tool = GraphQueryTool(_graph_client(ctx))
        resp = await tool.run(
            ToolRequest(tool.name, {"query": "co_holders", "customer_id": target.id},
                        caller_agent=AGENT_NAME, trace_id=ctx.request.trace_id)
        )
        ctx.tool_calls.append(resp.to_call_record(tool.name))
        rows = resp.result if resp.ok and resp.result else []
        # 图库不可用（连不上、超时）时不能当成"没有共同持仓"，降级说明交给统一 notice
        graph_down = graph_unavailable(resp) or "neo4j" in result.degraded
        visible: list[tuple[str, list[str]]] = []
        for row in rows:
            try:
                await authorize(ctx.principal, GRAPH_VIEW_PERMISSION, CustomerResource(row["customer_id"]),
                                AGENT_NAME, db=ctx.db)
            except ForbiddenError:
                continue
            holder_name = await ctx.db.scalar(select(SysUser.real_name).where(SysUser.id == row["customer_id"]))
            if holder_name:
                visible.append((holder_name, list(row["products"])))
                co_holder_names.append(holder_name)
        if visible:
            co_holder_evidence.append(
                f"与{target.name}有共同持仓的客户（均在你名下）："
                + "；".join(f"{n}，共同持有{'、'.join(ps)}" for n, ps in visible)
            )
        elif not graph_down:
            co_holder_evidence.append(f"在你名下的客户中，没有其他客户与{target.name}存在共同持仓。")
    if entities.ambiguous:
        name = next(iter(entities.ambiguous))
        return {"result": HandlerResult(text=prompts.AMBIGUOUS_TEXT.format(name=name))}
    if entities.empty:
        return {"result": HandlerResult(text=prompts.NOTHING_TO_COMPARE_TEXT)}

    refs = [e.ref for e in result.evidence if e.source == "vector"]
    extras = {
        "entities": {
            "customers": [c.name for c in entities.customers],
            "products": [p.name for p in entities.products],
            "industries": [i["name"] for i in entities.industries],
            "managers": list(entities.managers),
        },
        "common_holdings": result.data.get("common_holdings"),
        "industry_distribution": result.data.get("industry_distribution"),
        "graph_facts": result.graph_facts,
        "vector_hits": result.vector_hits,
        "fusion_evidence": [e.ref for e in result.evidence if e.source == "vector"],
    }
    # 共同持仓对方客户的姓名同样脱敏（架构 4.10），换占位符后还原由 masker 统一处理
    names = sorted(
        {c.name for c in entities.customers if len(c.name) >= 2} | set(await customer_names(ctx)) | set(co_holder_names)
    )
    evidence_text = format_evidence(result.evidence) or "（没有查到相关证据）"
    if co_holder_evidence:
        evidence_text = "共同持仓交集：\n" + "\n".join(co_holder_evidence) + "\n\n" + evidence_text
    prompt_vars = {  # 系统提示词里的 {question} 由 generate 统一填本轮问题
        "evidence": evidence_text,
        "notice": result.notice or "无",
    }
    return {"answer": AnswerDraft("对比分析", prompt_vars, names, extras, refs)}


def route_after_facts(state: AdvisorState) -> Literal["generate", "done"]:
    return "done" if state.get("result") is not None else "generate"


# ---------------------------------------------------------------------------
# 机制解释（验收修复 2026-12-09，FAQ 题 12/13/14）：机制台账 + RAG 检索 + 真实长期记忆。
# 核心口径来自 prompts.MECHANISM_LEDGER（以代码实现为准），LLM 只组织语言，不编造。
# 记忆类问题查真实长期记忆（recall 节点已召回并重排，这里直接引用 ctx.memory_block）。
# ---------------------------------------------------------------------------
async def mechanism_node(state: AdvisorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    from app.ai.rag.retrieval.langchain_retriever import KnowledgeRetriever

    question = ctx.message
    memory_text = ""
    if any(keyword in question for keyword in _MEMORY_KEYWORDS):
        customer_id = ctx.request.customer_id or ctx.principal.customer_id
        if customer_id is None:
            return {"result": HandlerResult(text=prompts.MECHANISM_NEED_CUSTOMER_TEXT)}
        # 记忆已于 recall 节点召回（含场景重排）；这里如实引用，无记忆则传空串由提示词声明
        memory_text = ctx.memory_block or ""

    references = ""
    refs: list[dict[str, Any]] = []
    try:
        retriever = KnowledgeRetriever(collection="product", access_scopes=frozenset({"公开", "内部"}), top_k=3)
        docs, result = await retriever.asearch(question)
        ctx.tool_calls.append(
            {"tool": "rag_search", "status": "success" if docs else "empty",
             "execution_time_ms": result.elapsed_ms if result else 0}
        )
        if docs:
            references = "\n\n".join(
                f"[{i}] 来源《{d.metadata['source']}》 {d.metadata['title']}\n{d.page_content[:500]}"
                for i, d in enumerate(docs, 1)
            )
            refs = [
                {"source": d.metadata["source"], "title": d.metadata["title"], "score": d.metadata.get("score")}
                for d in docs
            ]
        if (not docs) and result is not None and result.degraded:
            for reason in result.degraded:
                ctx.add_degraded(reason)
    except Exception:  # noqa: BLE001 - 检索失败不阻断：机制台账是唯一事实来源，降级继续
        logging.getLogger("app.agent.advisor").warning("投顾机制解释检索失败，仅用机制台账回答", exc_info=True)
        ctx.add_degraded("rag")

    names = await customer_names(ctx)
    variables = {
        "ledger": prompts.MECHANISM_LEDGER,
        "references": references or "（本次检索未命中参考资料，按机制台账作答）",
        "memory": memory_text or "（暂无该客户的记忆记录）",
        "history": history(ctx),
        "question": question,
    }
    chain = prompts.MECHANISM_PROMPT | ctx.llm.chat_model(masker=ctx.masker, customer_names=names)
    common = {"source_references": refs, "suggestions": SUGGESTIONS[INTENT_MECHANISM], "extras": {}}
    if ctx.stream:
        return {"result": HandlerResult(stream=_stream_text(ctx, chain, variables), **common)}
    try:
        msg = await chain.ainvoke(variables)
    except BusinessError:
        raise
    except Exception:  # noqa: BLE001
        logging.getLogger("app.agent.advisor").warning("投顾机制解释生成失败", exc_info=True)
        return {"result": HandlerResult(text=prompts.MECHANISM_FALLBACK_TEXT, **common)}
    _note_backup(ctx, msg)
    return {"result": HandlerResult(text=_text(msg).strip(), **common)}


async def generate(state: AdvisorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """LCEL：ANSWER_PROMPTS[意图] | chat_model()。流式时产出逐块文本，由骨架的 respond 节点发 delta。"""
    ctx = runtime.context.ctx
    draft = state["answer"]
    chain = prompts.ANSWER_PROMPTS[draft.intent] | ctx.llm.chat_model(masker=ctx.masker, customer_names=draft.names)
    # question 同时填 human 消息和对比分析系统提示词里的 {question}
    inputs = {**draft.prompt_vars, "history": history(ctx), "question": ctx.message}
    common = {"source_references": draft.refs, "suggestions": SUGGESTIONS.get(draft.intent, []), "extras": draft.extras}
    notice = draft.extras.get("risk_alert_notice")
    if ctx.stream:
        async def stream_with_notice() -> AsyncIterator[str]:
            async for chunk in _stream_text(ctx, chain, inputs):
                yield chunk
            if notice:
                yield "\n\n" + notice

        return {"result": HandlerResult(stream=stream_with_notice(), **common)}
    msg = await chain.ainvoke(inputs)
    _note_backup(ctx, msg)
    text = _text(msg).strip()
    if notice and notice not in text:
        text += "\n\n" + notice
    return {"result": HandlerResult(text=text, **common)}


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------
def build_advisor_graph() -> StateGraph:
    """未编译的子图，由骨架编译并挂到 handle 节点。"""
    g = StateGraph(AdvisorState, context_schema=AgentRun)
    g.add_node("resolve_customer", resolve_customer)
    g.add_node("recommend", recommend_node)
    g.add_node("holdings", holdings_node)
    g.add_node("allocation", allocation_node)
    g.add_node("compare", compare_node)
    g.add_node("mechanism", mechanism_node)
    g.add_node("reject", reject)
    g.add_node("generate", generate)

    g.add_conditional_edges(
        START, route_entry,
        {"resolve_customer": "resolve_customer", "compare": "compare", "mechanism": "mechanism", "reject": "reject"},
    )
    g.add_conditional_edges(
        "resolve_customer",
        route_after_resolve,
        {"recommend": "recommend", "holdings": "holdings", "allocation": "allocation", "done": END},
    )
    for node in ("recommend", "holdings", "allocation", "compare"):
        g.add_conditional_edges(node, route_after_facts, {"generate": "generate", "done": END})
    g.add_edge("mechanism", END)
    g.add_edge("reject", END)
    g.add_edge("generate", END)
    return g
