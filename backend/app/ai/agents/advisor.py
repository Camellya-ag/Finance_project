"""投顾 Agent（FR-405 至 FR-408，架构 3.2、4.1、4.8）。

意图 4 类：产品推荐、持仓分析、资产配置、对比分析。

- 入口权限 chat.advisor（理财顾问、风控专员、管理员；客户、客户经理 403）。理财顾问只能问名下客户：
  请求里的 customer_id 由骨架做对象级授权；问题里点名的客户由 GraphRAG 的实体识别逐个授权，
  全部不在名下 403。能力上限只含只读权限码，投顾不能下单。
- 产品推荐：app/service/recommendation.recommend（画像 → 适当性过滤 → 图谱增强 → rank_products → 理由）。
  风评过期、缺失或年龄熔断时不出推荐，如实说明原因。返回体带 recommendations、reasoning、risk_alert_notice。
- 持仓分析：MySQL 持仓 + 图谱行业分布（按市值乘行业权重，合计 100%）+ 持仓穿透到市场。
  图库不可用时只给 MySQL 持仓，并明确说"图谱服务不可用，无法判断行业穿透"，degraded 带 neo4j。
- 资产配置（FR-408，简版）：按画像风险等级取 weights.yaml 里的比例，对比当前持仓的产品类型占比。
- 对比分析：GraphRAG（实体识别 → 多跳查询 → 与向量检索按融合权重排序）。"两位客户的共同持仓"、
  "某基金的基金经理还管理哪些产品"、"某行业有哪些产品"、产品之间的对比都走这里。
- 事实由服务端算好放进提示词，LLM 只组织语言；送 LLM 前客户姓名、证件、手机、银行卡按 mask.py 换成占位符。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import func, select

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
from app.ai.prompts import advisor as prompts
from app.ai.tools.base import ToolRequest
from app.ai.tools.graph_tools import (
    GraphCustomerHoldingsTool,
    GraphIndustryDistributionTool,
    graph_unavailable,
)
from app.ai.tools.neo4j_tool import Neo4jClient
from app.core.exceptions import BusinessError, ForbiddenError
from app.core.security.policy import CustomerResource
from app.model.entities import FinCustomerProfile, FinHoldings, FinProduct, SysUser
from app.service.graph_rag import (
    GRAPH_UNAVAILABLE_NOTICE,
    CustomerEntity,
    Entities,
    GraphRAG,
    format_evidence,
    recognize_entities,
)
from app.service.ranking import get_weights
from app.service.recommendation import GRAPH_DEGRADED_NOTE, recommend
from app.service.suitability import today_bj

logger = logging.getLogger("app.agent.advisor")

FALLBACK_TEXT = "抱歉，投顾服务暂时不可用，请稍后重试。"
INTENTS = ("产品推荐", "持仓分析", "资产配置", "对比分析")  # FR-407 的 4 类
OTHER_INTENT = "其他"
ALL_LABELS = (*INTENTS, OTHER_INTENT)

_PERMISSION_BY_INTENT = {
    "产品推荐": "product.recommend",
    "持仓分析": "graph.view",
    "资产配置": "product.recommend",
    "对比分析": "graph.view",
}

_SUGGESTIONS = {
    "产品推荐": ["帮我分析一下该客户的持仓", "该客户的资产配置比例怎么建议？"],
    "持仓分析": ["该客户适合推荐什么产品？", "该客户的资产配置比例怎么建议？"],
    "资产配置": ["该客户适合推荐什么产品？", "该客户的持仓集中在哪些行业？"],
    "对比分析": ["某基金经理还管理哪些产品？", "两位客户有什么共同持仓？"],
}


def _fmt_money(v: Any) -> str:
    return "-" if v is None else f"{Decimal(str(v)):,.2f}"


@register_agent
class AdvisorAgent(AgentBase):
    name: ClassVar[str] = "advisor"
    label: ClassVar[str] = "投顾"
    entry_permission: ClassVar[str] = "chat.advisor"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {"chat.advisor", "product.recommend", "graph.view", "profile.view"}
    )
    fallback_text: ClassVar[str] = FALLBACK_TEXT

    def __init__(self, llm=None, memory=None, graph_client: Neo4jClient | None = None) -> None:
        super().__init__(llm, memory)
        self._graph_client = graph_client

    # -- 钩子 -------------------------------------------------------------------
    def _scenario_name(self) -> str:
        return "investment_advice"

    def required_permission(self, intent: str) -> str:
        return _PERMISSION_BY_INTENT.get(intent, "chat.unknown")  # 不认识的意图：没有角色持有，失败即关闭

    def build_resource(self, ctx: AgentContext, intent: IntentResult) -> CustomerResource | None:
        # 请求里指定了客户就要过对象级授权：顾问只能指定名下客户
        target = ctx.request.customer_id
        return CustomerResource(target) if target is not None else None

    def get_handler(self, intent: str) -> Handler:
        handlers: dict[str, Handler] = {
            "产品推荐": self._handle_recommend,
            "持仓分析": self._handle_holdings,
            "资产配置": self._handle_allocation,
            "对比分析": self._handle_compare,
        }
        if intent not in handlers:
            raise ForbiddenError("不允许执行该操作")
        return handlers[intent]

    # -- 意图分类 ----------------------------------------------------------------
    async def classify_intent(self, ctx: AgentContext) -> IntentResult:
        names = await self._customer_names(ctx)
        messages = [
            {"role": "system", "content": prompts.CLASSIFY_SYSTEM},
            *history_as_messages(ctx.history, 4),
            {"role": "user", "content": ctx.message},
        ]
        try:
            data, res = await ctx.llm.chat_json(messages, masker=ctx.masker, customer_names=names)
        except ValueError:
            logger.warning("投顾意图分类输出无法解析为 JSON")
            return IntentResult(name="未知", confidence=0.0)
        if res.used_backup:
            ctx.add_degraded("llm_backup")
        name = str(data.get("intent", "")).strip()
        try:
            confidence = max(0.0, min(1.0, float(data.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0.0
        clarify = (data.get("clarify_question") or "").strip() or None
        if name not in ALL_LABELS or name == OTHER_INTENT:
            return IntentResult(name="未知", confidence=0.0, clarify_question=clarify)
        return IntentResult(name=name, confidence=confidence, clarify_question=clarify, data={"names": names})

    async def _customer_names(self, ctx: AgentContext) -> list[str]:
        """本轮消息和近几条上文里出现的客户姓名，送 LLM 前换成 <CUST_n>（架构 4.10）；再加上请求指定的客户。"""
        if ctx.intent is not None and "names" in ctx.intent.data:
            names = list(ctx.intent.data["names"])
        else:
            text = " ".join([ctx.message, *(m["content"] for m in history_as_messages(ctx.history, 4))])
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

    # -- 公共 --------------------------------------------------------------------
    async def _target_customer(self, ctx: AgentContext) -> tuple[int | None, HandlerResult | None]:
        """要分析的客户：请求里的 customer_id 优先；没有就从问题里认姓名（逐个授权）。
        返回 (客户编号, 需要直接返回的提示)。"""
        if ctx.request.customer_id is not None:
            return ctx.request.customer_id, None
        entities = await recognize_entities(
            ctx.db,
            ctx.message,
            principal=ctx.principal,
            via_agent=self.name,
            client=self._graph_client,
            degraded=ctx.degraded,
        )
        if entities.ambiguous:
            name = next(iter(entities.ambiguous))
            return None, HandlerResult(text=prompts.AMBIGUOUS_TEXT.format(name=name))
        if len(entities.customers) == 1:
            return entities.customers[0].id, None
        return None, HandlerResult(text=prompts.NEED_CUSTOMER_TEXT)

    async def _generate(
        self,
        ctx: AgentContext,
        system: str,
        *,
        names: list[str],
        extras: dict[str, Any],
        intent: str,
        refs: list[dict[str, Any]] | None = None,
    ) -> HandlerResult:
        messages = [
            {"role": "system", "content": system},
            *history_as_messages(ctx.history, 4),
            {"role": "user", "content": ctx.message},
        ]
        suggestions = _SUGGESTIONS.get(intent, [])
        refs = refs or []
        if ctx.stream:
            stream = ctx.llm.stream_chat(messages, masker=ctx.masker, customer_names=names)
            return HandlerResult(
                stream=_track_backup(ctx, stream), source_references=refs, suggestions=suggestions, extras=extras
            )
        res = await ctx.llm.chat(messages, masker=ctx.masker, customer_names=names)
        if res.used_backup:
            ctx.add_degraded("llm_backup")
        return HandlerResult(text=res.content.strip(), source_references=refs, suggestions=suggestions, extras=extras)

    async def _customer_label(self, ctx: AgentContext, customer_id: int) -> tuple[str, list[str]]:
        real = await ctx.db.scalar(select(SysUser.real_name).where(SysUser.id == customer_id))
        label = real or f"客户{customer_id}"
        return label, sorted({*await self._customer_names(ctx), *([real] if real and len(real) >= 2 else [])})

    async def _profile(self, ctx: AgentContext, customer_id: int) -> FinCustomerProfile | None:
        return (
            await ctx.db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id))
        ).first()

    @staticmethod
    def _risk_text(profile: FinCustomerProfile | None) -> str:
        if profile is None or not profile.risk_level_code:
            return "未评估"
        return f"{profile.risk_level or ''}（{profile.risk_level_code}）"

    # -- 产品推荐 ----------------------------------------------------------------
    async def _handle_recommend(self, ctx: AgentContext) -> HandlerResult:
        cid, prompt = await self._target_customer(ctx)
        if cid is None:
            assert prompt is not None  # noqa: S101
            return prompt
        extras: dict[str, Any] = {"recommendations": [], "reasoning": "", "risk_alert_notice": None}
        try:
            rec = await recommend(ctx.db, cid, client=self._graph_client, trace_id=ctx.request.trace_id)
        except BusinessError as exc:
            # 1005：风评过期、缺失、年龄熔断等，不出推荐（FR-209）。原因码放进返回体，便于前端展示
            reason = exc.data.get("reason_code") if isinstance(exc.data, dict) else None
            extras["reason_code"] = reason
            extras["reasoning"] = f"适当性校验未通过，不生成推荐（{reason}）"
            return HandlerResult(text=prompts.NOT_RECOMMENDABLE_TEXT.format(message=exc.message), extras=extras)
        ctx.tool_calls.extend(rec.tool_calls)
        for reason in rec.degraded:
            ctx.add_degraded(reason)
        extras.update(
            recommendations=[r.to_dict() for r in rec.recommendations],
            reasoning=rec.reasoning,
            risk_alert_notice=rec.risk_alert_notice,
            rule_version=rec.rule_version,
        )
        if not rec.recommendations:
            return HandlerResult(text=rec.shortage_note or "当前没有可推荐的产品。", extras=extras)

        notes = [n for n in (rec.shortage_note, rec.risk_alert_notice) if n]
        if "neo4j" in rec.degraded:
            notes.append(GRAPH_DEGRADED_NOTE)
        lines = []
        for i, r in enumerate(rec.recommendations, 1):
            lines.append(
                f"{i}. {r.product_name}（{r.risk_level}），预期收益 {r.expected_return or '-'}%，评分 {r.score}"
            )
            lines.extend(f"   理由：{x.text}" for x in r.reasons)
        label, names = await self._customer_label(ctx, cid)
        profile = await self._profile(ctx, cid)
        system = prompts.RECOMMEND_SYSTEM.format(
            customer=label,
            risk_level=self._risk_text(profile),
            extra="说明：" + "；".join(notes) if notes else "",
            recommendations="\n".join(lines),
        )
        return await self._generate(ctx, system, names=names, extras=extras, intent="产品推荐")

    # -- 持仓分析 ----------------------------------------------------------------
    async def _holdings_rows(self, ctx: AgentContext, cid: int):
        stmt = (
            select(FinHoldings, FinProduct)
            .join(FinProduct, FinProduct.id == FinHoldings.product_id)
            .where(FinHoldings.customer_id == cid, FinHoldings.status == "持有中")
            .order_by(FinHoldings.current_value.desc(), FinHoldings.id)
        )
        return (await ctx.db.execute(stmt)).all()

    async def _handle_holdings(self, ctx: AgentContext) -> HandlerResult:
        cid, prompt = await self._target_customer(ctx)
        if cid is None:
            assert prompt is not None  # noqa: S101
            return prompt
        rows = await self._holdings_rows(ctx, cid)
        extras: dict[str, Any] = {"holdings": [], "industry_distribution": [], "markets": []}
        if not rows:
            return HandlerResult(text=prompts.NO_HOLDINGS_TEXT, extras=extras)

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
        dist_resp = await GraphIndustryDistributionTool(self._graph_client).run(
            ToolRequest("graph_industry_distribution", {"customer_id": cid}, self.name, ctx.request.trace_id)
        )
        ctx.tool_calls.append(dist_resp.to_call_record("graph_industry_distribution"))
        if graph_unavailable(dist_resp):
            ctx.add_degraded("neo4j")
            notice = GRAPH_UNAVAILABLE_NOTICE
        elif dist_resp.ok and dist_resp.result:
            dist = dist_resp.result
            extras["industry_distribution"] = dist
            industry_text = "行业分布（按市值乘行业权重，合计 100%）：\n" + "\n".join(
                f"- {d['industry']}：{d['ratio']:.2f}%" for d in dist
            )
            mk_resp = await GraphCustomerHoldingsTool(self._graph_client).run(
                ToolRequest("graph_customer_holdings", {"customer_id": cid}, self.name, ctx.request.trace_id)
            )
            ctx.tool_calls.append(mk_resp.to_call_record("graph_customer_holdings"))
            if mk_resp.ok and mk_resp.result:
                markets = list(
                    dict.fromkeys(i["market"] for h in mk_resp.result for i in h["industries"] if i["market"])
                )
                extras["markets"] = markets
                if markets:
                    industry_text += "\n持仓穿透到的市场：" + "、".join(markets)
        else:
            industry_text = "该客户持仓没有行业信息。"

        label, names = await self._customer_label(ctx, cid)
        profile = await self._profile(ctx, cid)
        system = prompts.HOLDINGS_SYSTEM.format(
            customer=label,
            risk_level=self._risk_text(profile),
            holdings="\n".join(holding_lines),
            industry=industry_text,
            notice=notice,
        )
        return await self._generate(ctx, system, names=names, extras=extras, intent="持仓分析")

    # -- 资产配置（FR-408 简版）-----------------------------------------------------
    async def _handle_allocation(self, ctx: AgentContext) -> HandlerResult:
        cid, prompt = await self._target_customer(ctx)
        if cid is None:
            assert prompt is not None  # noqa: S101
            return prompt
        profile = await self._profile(ctx, cid)
        extras: dict[str, Any] = {"allocation": None}
        if profile is None or not profile.risk_level_code:
            return HandlerResult(text=prompts.NO_PROFILE_TEXT, extras=extras)
        ratios = get_weights().allocation[profile.risk_level_code]
        extras["allocation"] = {"risk_level_code": profile.risk_level_code, "ratios": ratios}

        rows = await self._holdings_rows(ctx, cid)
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
        label, names = await self._customer_label(ctx, cid)
        system = prompts.ALLOCATION_SYSTEM.format(
            customer=label,
            risk_level=self._risk_text(profile) + notes,
            allocation="\n".join(f"- {k} {v}%" for k, v in ratios.items()),
            current=current,
        )
        return await self._generate(ctx, system, names=names, extras=extras, intent="资产配置")

    # -- 对比分析（GraphRAG）--------------------------------------------------------
    async def _handle_compare(self, ctx: AgentContext) -> HandlerResult:
        req_cid = ctx.request.customer_id
        rag = GraphRAG(self._graph_client)
        result = await rag.retrieve(
            ctx.db,
            ctx.message,
            hint_customer_ids=(req_cid,) if req_cid is not None else (),
            principal=ctx.principal,
            via_agent=self.name,
            trace_id=ctx.request.trace_id,
        )
        entities: Entities = result.entities
        # 请求里指定了客户、问题里又点了另一位：两人一起对比（共同持仓）
        if req_cid is not None and len(entities.customers) == 1 and entities.customers[0].id != req_cid:
            name = await ctx.db.scalar(select(SysUser.real_name).where(SysUser.id == req_cid))
            entities.customers.insert(0, CustomerEntity(req_cid, name or f"客户{req_cid}"))
            result = await rag.retrieve_for_entities(ctx.message, result, trace_id=ctx.request.trace_id)
        ctx.tool_calls.extend(result.tool_calls)
        for reason in result.degraded:
            ctx.add_degraded(reason)
        if entities.ambiguous:
            name = next(iter(entities.ambiguous))
            return HandlerResult(text=prompts.AMBIGUOUS_TEXT.format(name=name))
        if entities.empty:
            return HandlerResult(text=prompts.NOTHING_TO_COMPARE_TEXT)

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
        }
        names = sorted({c.name for c in entities.customers if len(c.name) >= 2} | set(await self._customer_names(ctx)))
        system = prompts.COMPARE_SYSTEM.format(
            question=ctx.message,
            evidence=format_evidence(result.evidence) or "（没有查到相关证据）",
            notice=result.notice or "无",
        )
        return await self._generate(ctx, system, names=names, extras=extras, refs=refs, intent="对比分析")


async def _track_backup(ctx: AgentContext, stream: LLMStream) -> AsyncIterator[str]:
    async for piece in stream:
        yield piece
    if stream.used_backup:
        ctx.add_degraded("llm_backup")
