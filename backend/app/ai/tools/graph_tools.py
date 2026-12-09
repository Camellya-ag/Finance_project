"""图谱工具（FR-403，架构 4.12）：客户持仓、产品行业、适配产品、行业分布，外加通用的 graph_query。

都按 BaseTool 协议写，调用方只走 run：超时 3 秒（架构 4.12 的 Neo4j 口径）、耗时统计、异常归类在 BaseTool 里。
图库连不上时 run 返回 status=error、error="GraphUnavailableError"（超时是 "TimeoutError"），
调用方用 graph_unavailable(resp) 判断后走降级，不能当作"没有数据"（架构 4.9）。

适配产品工具返回的是图谱里的 SUITABLE_FOR 关系，只用于展示；推荐和下单的适当性判断一律走 SuitabilityService。
"""

from __future__ import annotations

from typing import Any

from app.ai.tools.base import BaseTool, ToolResponse, ToolStatus
from app.ai.tools.neo4j_tool import Neo4jClient, get_neo4j
from app.core.exceptions import BadRequestError
from app.service import graph as graph_svc

GRAPH_TIMEOUT_SECONDS = 3.0
_UNAVAILABLE_ERRORS = ("GraphUnavailableError", "TimeoutError")


def graph_unavailable(resp: ToolResponse) -> bool:
    """工具失败是否因为图库不可用（连不上、超时、Cypher 执行失败）。"""
    return resp.status in (ToolStatus.ERROR, ToolStatus.TIMEOUT) and resp.error in _UNAVAILABLE_ERRORS


class _GraphTool(BaseTool):
    timeout_seconds = GRAPH_TIMEOUT_SECONDS

    def __init__(self, client: Neo4jClient | None = None) -> None:
        self._client = client

    @property
    def client(self) -> Neo4jClient:
        return self._client if self._client is not None else get_neo4j()


def _int_id(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise BadRequestError(f"{name} 必须是正整数")
    return value


def _text(parameters: dict[str, Any], key: str) -> str:
    value = parameters.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BadRequestError(f"{key} 不能为空")
    return value.strip()


class GraphCustomerHoldingsTool(_GraphTool):
    """客户持仓穿透：持仓产品 → 所属行业（带权重）→ 市场。"""

    name = "graph_customer_holdings"

    async def _execute(self, parameters: dict[str, Any]) -> list[dict[str, Any]]:
        return await graph_svc.customer_holdings(self.client, _int_id(parameters.get("customer_id"), "customer_id"))


class GraphProductIndustryTool(_GraphTool):
    """产品所属行业：产品 → 行业（带权重）→ 市场，以及基金经理。参数 product_ids（列表）。"""

    name = "graph_product_industry"

    async def _execute(self, parameters: dict[str, Any]) -> dict[int, dict[str, Any]]:
        ids = parameters.get("product_ids")
        if not isinstance(ids, list) or not ids:
            raise BadRequestError("product_ids 必须是非空列表")
        return await graph_svc.product_industries(self.client, [_int_id(i, "product_ids") for i in ids])


class GraphSuitableProductsTool(_GraphTool):
    """适配产品：图谱里 客户 → 风险等级 ← SUITABLE_FOR ← 产品。只展示，不做适当性判断。"""

    name = "graph_suitable_products"

    async def _execute(self, parameters: dict[str, Any]) -> list[dict[str, Any]]:
        cid = _int_id(parameters.get("customer_id"), "customer_id")
        return await graph_svc.suitable_products_for_customer(self.client, cid)


class GraphIndustryDistributionTool(_GraphTool):
    """行业分布：按市值乘行业权重汇总，占比合计 100%（复用 industry_concentration）。"""

    name = "graph_industry_distribution"

    async def _execute(self, parameters: dict[str, Any]) -> list[dict[str, Any]]:
        cid = _int_id(parameters.get("customer_id"), "customer_id")
        return await graph_svc.industry_concentration(self.client, cid)


class GraphQueryTool(_GraphTool):
    """通用多跳查询（架构 Agent 列表里的 graph_query）：共同持仓、基金经理的产品、行业覆盖的产品。"""

    name = "graph_query"

    async def _execute(self, parameters: dict[str, Any]) -> list[dict[str, Any]]:
        kind = parameters.get("query")
        if kind == "common_holdings":
            a = _int_id(parameters.get("a"), "a")
            b = _int_id(parameters.get("b"), "b")
            return await graph_svc.common_holdings(self.client, a, b)
        if kind == "co_holders":
            cid = _int_id(parameters.get("customer_id"), "customer_id")
            return await graph_svc.co_holders(self.client, cid)
        if kind == "manager_products":
            return await graph_svc.manager_products(self.client, _text(parameters, "manager"))
        if kind == "industry_products":
            return await graph_svc.industry_products(self.client, _text(parameters, "industry"))
        raise BadRequestError("不支持的图谱查询")
