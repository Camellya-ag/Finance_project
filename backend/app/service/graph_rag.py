"""GraphRAG（FR-404，架构 4.8、4.9）：实体识别 → Neo4j 多跳查询 → 与向量检索结果按融合权重排序。

1. 实体识别：客户（MySQL 的真实姓名，图谱里姓名已脱敏所以不能用图谱匹配）、
   产品（名称、编码）、基金经理（fin_product.fund_manager）、行业（图谱词典，图库不可用时为空）。
   同名客户按请求里指定的 customer_id 消歧，消歧不了就列入 ambiguous，不乱选。
   2026-12-08 起不再有"客户 A/B"别名（OQ-50：customer_a/customer_b 账号已删除）。
   传入 principal 时，每位被点到的客户都要过 authorize 对象级判定：全部不在名下抛 403；部分在名下只留在名下的。
2. 多跳查询（都经图谱工具，timeout 3 秒、写 tool_calls）：
   客户 → 持仓产品 → 行业 → 市场；客户行业分布；两位客户共同持仓；产品 → 基金经理 → 其他产品；
   基金经理 → 产品；行业 → 产品。每条事实带跳数。
3. 融合排序：向量片段得分 = vector_weight × 相似度；图谱事实得分 = graph_weight × 相关度
   （跳数衰减：1 跳 = 1，每多一跳减 graph_hop_decay；再按覆盖的已识别实体比例折算，
   同时串起问题里多个实体的事实排前面）。
   权重读 weights.yaml，不写死；取前 top_k 条交给 LLM。
4. 降级（架构 4.9）：图库不可用时不查图谱、结果 degraded 带 "neo4j"，notice 写明"图谱服务不可用，无法判断行业穿透"，
   调用方必须把这句话带进回复，不能把"没查到"当成"没有"。向量检索降级沿用 RAG 一侧的 milvus/embedding 标记。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.contract import ALL_SCOPES
from app.ai.tools.base import BaseTool, ToolRequest
from app.ai.tools.graph_tools import (
    GraphCustomerHoldingsTool,
    GraphIndustryDistributionTool,
    GraphProductIndustryTool,
    GraphQueryTool,
    graph_unavailable,
)
from app.ai.tools.neo4j_tool import Neo4jClient, get_neo4j
from app.ai.tools.rag_search import RagSearchTool
from app.core.exceptions import ForbiddenError
from app.core.security.policy import CustomerResource, authorize
from app.core.security.principal import Principal
from app.model.entities import FinProduct, SysUser
from app.service.graph import entity_dictionary
from app.service.ranking import GraphRagWeights, get_weights

logger = logging.getLogger("app.graph_rag")

GRAPH_UNAVAILABLE_NOTICE = "图谱服务不可用，无法判断行业穿透"
GRAPH_VIEW_PERMISSION = "graph.view"
_PRODUCT_PREFIX = "XX"  # 种子里产品名统一带 XX 前缀，提问时常省略
_MIN_NAME_LEN = 2


# ---------------------------------------------------------------------------
# 实体
# ---------------------------------------------------------------------------
@dataclass
class CustomerEntity:
    id: int
    name: str


@dataclass
class ProductEntity:
    id: int
    code: str
    name: str


@dataclass
class Entities:
    customers: list[CustomerEntity] = field(default_factory=list)
    products: list[ProductEntity] = field(default_factory=list)
    industries: list[dict[str, str]] = field(default_factory=list)  # {code, name}
    managers: list[str] = field(default_factory=list)
    ambiguous: dict[str, list[int]] = field(default_factory=dict)  # 姓名 → 同名客户编号

    @property
    def empty(self) -> bool:
        return not (self.customers or self.products or self.industries or self.managers)


@dataclass
class Evidence:
    source: Literal["vector", "graph"]
    text: str
    relevance: float  # 向量：相似度；图谱：按跳数算的相关度（都在 0–1）
    score: float  # 融合分 = 权重 × relevance
    entities: tuple[str, ...] = ()
    hops: int = 0
    ref: dict[str, Any] = field(default_factory=dict)


@dataclass
class GraphRAGResult:
    entities: Entities
    evidence: list[Evidence]
    degraded: list[str] = field(default_factory=list)
    notice: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    graph_facts: int = 0
    vector_hits: int = 0
    all_evidence: list[Evidence] = field(default_factory=list)
    data: dict[str, Any] = field(
        default_factory=dict
    )  # 结构化结果：industry_distribution（客户编号 → 列表）、common_holdings


# ---------------------------------------------------------------------------
# 实体识别
# ---------------------------------------------------------------------------
_industry_cache: dict[str, Any] = {"data": None}


def reset_entity_cache() -> None:
    _industry_cache["data"] = None


def _take(text: str, names: list[tuple[str, Any]]) -> tuple[list[Any], str]:
    """在 text 里找出现的名称（长的优先），命中的片段从文本里抠掉，避免短名重复命中。"""
    found: list[Any] = []
    for name, payload in sorted(names, key=lambda x: -len(x[0])):
        if len(name) >= _MIN_NAME_LEN and name in text:
            found.append(payload)
            text = text.replace(name, "\x00" * len(name))
    return found, text


async def _industry_dictionary(
    client: Neo4jClient, tool_calls: list[dict[str, Any]], degraded: list[str]
) -> list[dict[str, str]]:
    cached = _industry_cache["data"]
    if cached is not None:
        return cached
    try:
        data = (await entity_dictionary(client))["industry"]
    except Exception as exc:  # noqa: BLE001 - 图库不可用：词典为空并标记降级
        logger.warning("行业词典读取失败: %s", type(exc).__name__)
        if "neo4j" not in degraded:
            degraded.append("neo4j")
        return []
    _industry_cache["data"] = data
    return data


async def recognize_entities(
    db: AsyncSession,
    text: str,
    *,
    hint_customer_ids: tuple[int, ...] = (),
    principal: Principal | None = None,
    via_agent: str | None = None,
    client: Neo4jClient | None = None,
    degraded: list[str] | None = None,
) -> Entities:
    """识别问题里的客户、产品、行业、基金经理。principal 为 None（离线脚本）时不做授权。"""
    degraded = degraded if degraded is not None else []
    entities = Entities()

    # 客户
    users = (
        await db.execute(select(SysUser.id, SysUser.real_name, SysUser.username).where(SysUser.user_type == "CUSTOMER"))
    ).all()
    by_name: dict[str, list[int]] = {}
    for uid, real_name, _ in users:
        if real_name:
            by_name.setdefault(real_name, []).append(uid)
    named, remaining = _take(text, [(n, (n, ids)) for n, ids in by_name.items()])
    groups: list[tuple[str, list[int]]] = list(named)

    for name, ids in groups:
        allowed = ids
        if principal is not None:
            allowed = []
            for cid in ids:
                try:
                    await authorize(principal, GRAPH_VIEW_PERMISSION, CustomerResource(cid), via_agent, db=db)
                    allowed.append(cid)
                except ForbiddenError:
                    continue
            if not allowed:
                raise ForbiddenError("不允许执行该操作")  # 点到的客户都不在名下：403，不泄露其他信息
        hinted = [c for c in allowed if c in hint_customer_ids]
        if len(allowed) == 1:
            entities.customers.append(CustomerEntity(allowed[0], name))
        elif len(hinted) == 1:
            entities.customers.append(CustomerEntity(hinted[0], name))
        else:
            entities.ambiguous[name] = allowed

    # 请求里指定了客户但文字里没提到：不在这里补，由调用方决定（它要先过授权）

    # 产品：名称（含省略 XX 前缀的写法）和编码
    products = (
        await db.execute(
            select(FinProduct.id, FinProduct.product_code, FinProduct.product_name, FinProduct.fund_manager)
        )
    ).all()
    candidates: list[tuple[str, ProductEntity]] = []
    for pid, code, pname, _ in products:
        ent = ProductEntity(pid, code, pname)
        candidates.append((pname, ent))
        candidates.append((code, ent))
        if pname.startswith(_PRODUCT_PREFIX):
            candidates.append((pname[len(_PRODUCT_PREFIX) :], ent))
    found, remaining = _take(text, candidates)
    seen: set[int] = set()
    for p in found:
        if p.id not in seen:
            seen.add(p.id)
            entities.products.append(p)

    # 基金经理
    managers = sorted({m for *_, m in products if m})
    found_managers, remaining = _take(remaining, [(m, m) for m in managers])
    entities.managers = list(dict.fromkeys(found_managers))

    # 行业（图谱词典）
    industries = await _industry_dictionary(client or get_neo4j(), [], degraded)
    found_ind, remaining = _take(remaining, [(i["name"], i) for i in industries])
    entities.industries = found_ind
    return entities


# ---------------------------------------------------------------------------
# 多跳查询 → 事实
# ---------------------------------------------------------------------------
def _pct(weight: float | None) -> str:
    return "" if weight is None else f"（权重 {weight * 100:.0f}%）"


@dataclass
class _Fact:
    text: str
    entities: tuple[str, ...]
    hops: int
    ref: dict[str, Any] = field(default_factory=dict)


class GraphRAG:
    def __init__(self, client: Neo4jClient | None = None, rag_tool: BaseTool | None = None) -> None:
        self._client = client
        self._rag = rag_tool or RagSearchTool()

    @property
    def weights(self) -> GraphRagWeights:
        return get_weights().graph_rag

    async def _run(self, tool: BaseTool, params: dict[str, Any], trace_id: str | None, result: GraphRAGResult):
        resp = await tool.run(ToolRequest(tool.name, params, caller_agent="advisor", trace_id=trace_id))
        result.tool_calls.append(resp.to_call_record(tool.name))
        if graph_unavailable(resp):
            if "neo4j" not in result.degraded:
                result.degraded.append("neo4j")
            result.notice = GRAPH_UNAVAILABLE_NOTICE
            return None
        return resp.result if resp.ok else None

    async def graph_facts(self, entities: Entities, trace_id: str | None, result: GraphRAGResult) -> list[_Fact]:
        facts: list[_Fact] = []
        client = self._client

        def unavailable() -> bool:
            return "neo4j" in result.degraded

        for cust in entities.customers:
            if unavailable():
                break
            holdings = await self._run(GraphCustomerHoldingsTool(client), {"customer_id": cust.id}, trace_id, result)
            if holdings is None:
                break
            if not holdings:
                facts.append(_Fact(f"{cust.name}目前没有持有中的产品", (cust.name,), 1))
                continue
            facts.append(
                _Fact(
                    f"{cust.name}持有 {len(holdings)} 款产品："
                    + "、".join(f"{h['product_name']}（{h['risk_level']}）" for h in holdings),
                    (cust.name, *(h["product_name"] for h in holdings)),
                    1,
                    {"customer_id": cust.id},
                )
            )
            markets: dict[str, str] = {}
            for h in holdings:
                inds = h["industries"]
                if inds:
                    facts.append(
                        _Fact(
                            f"{cust.name}持有的{h['product_name']}属于行业："
                            + "、".join(f"{i['industry']}{_pct(i['weight'])}" for i in inds),
                            (cust.name, h["product_name"], *(i["industry"] for i in inds)),
                            2,
                            {"customer_id": cust.id, "product_id": h["product_id"], "product_name": h["product_name"]},
                        )
                    )
                for i in inds:
                    if i["market"]:
                        markets.setdefault(i["market"], i["industry"])
            if markets:
                facts.append(
                    _Fact(
                        f"{cust.name}的持仓穿透到的市场：" + "、".join(markets),
                        (cust.name, *markets),
                        3,
                        {"customer_id": cust.id},
                    )
                )
            dist = await self._run(GraphIndustryDistributionTool(client), {"customer_id": cust.id}, trace_id, result)
            if dist is not None:
                result.data.setdefault("industry_distribution", {})[cust.id] = dist
            if dist:
                facts.append(
                    _Fact(
                        f"{cust.name}的持仓行业分布（按市值×行业权重，合计 100%）："
                        + "、".join(f"{d['industry']} {d['ratio']:.2f}%" for d in dist),
                        (cust.name, *(d["industry"] for d in dist)),
                        3,
                        {"customer_id": cust.id},
                    )
                )

        if len(entities.customers) >= 2 and not unavailable():
            a, b = entities.customers[0], entities.customers[1]
            common = await self._run(
                GraphQueryTool(client), {"query": "common_holdings", "a": a.id, "b": b.id}, trace_id, result
            )
            if common is not None:
                result.data["common_holdings"] = common
                text = (
                    f"{a.name}和{b.name}的共同持仓："
                    + "、".join(f"{c['product_name']}（{c['risk_level']}）" for c in common)
                    if common
                    else f"{a.name}和{b.name}没有共同持仓"
                )
                facts.append(_Fact(text, (a.name, b.name, *(c["product_name"] for c in common)), 2))

        if entities.products and not unavailable():
            info = await self._run(
                GraphProductIndustryTool(client), {"product_ids": [p.id for p in entities.products]}, trace_id, result
            )
            for prod in entities.products:
                item = (info or {}).get(prod.id)
                if not item:
                    continue
                if item["industries"]:
                    facts.append(
                        _Fact(
                            f"{prod.name}属于行业："
                            + "、".join(f"{i['industry']}{_pct(i['weight'])}" for i in item["industries"]),
                            (prod.name, *(i["industry"] for i in item["industries"])),
                            1,
                            {"product_id": prod.id, "product_name": prod.name},
                        )
                    )
                if item["manager"]:
                    facts.append(
                        _Fact(
                            f"{prod.name}的基金经理是{item['manager']}",
                            (prod.name, item["manager"]),
                            1,
                            {"product_id": prod.id, "product_name": prod.name},
                        )
                    )
                    others = await self._run(
                        GraphQueryTool(client),
                        {"query": "manager_products", "manager": item["manager"]},
                        trace_id,
                        result,
                    )
                    others = [o for o in (others or []) if o["product_id"] != prod.id]
                    if others:
                        facts.append(
                            _Fact(
                                f"{prod.name}的基金经理{item['manager']}还管理："
                                + "、".join(o["product_name"] for o in others),
                                (prod.name, item["manager"], *(o["product_name"] for o in others)),
                                2,
                                {"product_id": prod.id, "product_name": prod.name},
                            )
                        )

        for manager in entities.managers:
            if unavailable():
                break
            prods = await self._run(
                GraphQueryTool(client), {"query": "manager_products", "manager": manager}, trace_id, result
            )
            if prods:
                facts.append(
                    _Fact(
                        f"基金经理{manager}管理的产品：" + "、".join(p["product_name"] for p in prods),
                        (manager, *(p["product_name"] for p in prods)),
                        1,
                    )
                )

        for ind in entities.industries:
            if unavailable():
                break
            prods = await self._run(
                GraphQueryTool(client), {"query": "industry_products", "industry": ind["code"]}, trace_id, result
            )
            if prods:
                market = f"（所在市场：{prods[0]['market']}）" if prods[0]["market"] else ""
                facts.append(
                    _Fact(
                        f"行业{ind['name']}{market}覆盖的产品："
                        + "、".join(f"{p['product_name']}{_pct(p['weight'])}" for p in prods),
                        (ind["name"], *(p["product_name"] for p in prods)),
                        1,
                    )
                )
        return facts

    async def retrieve(
        self,
        db: AsyncSession,
        question: str,
        *,
        hint_customer_ids: tuple[int, ...] = (),
        principal: Principal | None = None,
        via_agent: str | None = None,
        trace_id: str | None = None,
        use_vector: bool = True,
    ) -> GraphRAGResult:
        result = GraphRAGResult(entities=Entities(), evidence=[])
        result.entities = await recognize_entities(
            db,
            question,
            hint_customer_ids=hint_customer_ids,
            principal=principal,
            via_agent=via_agent,
            client=self._client,
            degraded=result.degraded,
        )
        if "neo4j" in result.degraded:
            result.notice = GRAPH_UNAVAILABLE_NOTICE
        return await self.retrieve_for_entities(question, result, trace_id=trace_id, use_vector=use_vector)

    async def retrieve_for_entities(
        self, question: str, result: GraphRAGResult, *, trace_id: str | None = None, use_vector: bool = True
    ) -> GraphRAGResult:
        w = self.weights
        facts = await self.graph_facts(result.entities, trace_id, result)
        result.graph_facts = len(facts)
        ents = result.entities
        asked = {c.name for c in ents.customers} | {p.name for p in ents.products} | set(ents.managers)
        asked |= {i["name"] for i in ents.industries}

        def graph_relevance(fact: _Fact) -> float:
            """跳数衰减 × (0.5 + 0.5 × 覆盖的已识别实体比例)：串起问题里多个实体的事实排前面。"""
            hop = max(0.0, 1.0 - w.graph_hop_decay * (fact.hops - 1))
            coverage = len(asked & set(fact.entities)) / len(asked) if asked else 1.0
            return hop * (0.5 + 0.5 * coverage)

        evidence = [
            Evidence(
                source="graph",
                text=f.text,
                relevance=graph_relevance(f),
                score=w.graph_weight * graph_relevance(f),
                entities=f.entities,
                hops=f.hops,
                ref=f.ref,
            )
            for f in facts
        ]

        if use_vector:
            resp = await self._rag.run(
                ToolRequest(
                    "rag_search",
                    {"query": question, "collection": "product", "access_scopes": ALL_SCOPES},
                    caller_agent="advisor",
                    trace_id=trace_id,
                )
            )
            result.tool_calls.append(resp.to_call_record("rag_search"))
            for reason in resp.degraded_reasons:
                if reason not in result.degraded:
                    result.degraded.append(reason)
            if resp.ok and resp.result is not None:
                for hit in resp.result.hits:
                    # rel 用于证据排序：关键词降级没有相似度分数时按配置的默认值计。
                    # vector_score 只承认真实向量分数（有相似度且有切片索引），关键词命中为 0，不参与夸大融合分。
                    rel = min(1.0, max(0.0, hit.score if hit.score is not None else w.vector_missing_score))
                    vector_score = min(1.0, max(0.0, hit.score)) if (
                        hit.score is not None and hit.chunk_index is not None) else 0.0
                    # 仅按图谱事实中的完整产品名关联切片；不以共同客户或行业猜测为同一产品。
                    content = f"{hit.title}\n{hit.content}"
                    matches = [f for f in facts if f.ref.get("product_id") and f.ref.get("product_name")
                               and f.ref["product_name"] in content]
                    product_graph_scores: dict[int, float] = {}
                    for fact in matches:
                        pid = fact.ref["product_id"]
                        product_graph_scores[pid] = max(product_graph_scores.get(pid, 0.0), graph_relevance(fact))
                    graph_score = max(product_graph_scores.values(), default=0.0)
                    fused_score = w.vector_weight * vector_score + w.graph_weight * graph_score
                    evidence.append(
                        Evidence(
                            source="vector",
                            text=hit.content,
                            relevance=rel,
                            score=fused_score,
                            ref={
                                "source": hit.source,
                                "title": hit.title,
                                "source_id": hit.source_id,
                                "score": hit.score,
                                "doc_key": hit.doc_key,
                                "version": hit.version,
                                "access_scope": hit.access_scope,
                                "vector_score": vector_score,
                                "graph_score": graph_score,
                                "fusion_score": fused_score,
                                "matched_product_ids": sorted({f.ref["product_id"] for f in matches}),
                                "product_graph_scores": product_graph_scores,
                            },
                        )
                    )
                    result.vector_hits += 1

        evidence.sort(key=lambda e: -e.score)  # 稳定排序：同分保持"图谱在前、向量在后"的生成顺序
        result.all_evidence = evidence
        result.evidence = evidence[: w.top_k]
        return result


def format_evidence(evidence: list[Evidence], max_chars: int = 600) -> str:
    """交给 LLM 的证据文本：图谱事实和资料片段分开标记，带序号。"""
    lines = []
    for i, e in enumerate(evidence, 1):
        tag = "图谱事实" if e.source == "graph" else f"资料《{e.ref.get('source', '')}》"
        lines.append(f"[{i}] {tag}：{e.text[:max_chars]}")
    return "\n".join(lines)
