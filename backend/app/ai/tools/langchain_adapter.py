"""BaseTool → LangChain StructuredTool 适配层（OQ-39，架构 4.12）。

工具实现（`graph_tools.py`、`rag_search.py`）保持原样：调用方仍走 BaseTool.run，
超时、耗时统计、异常归类、tool_calls 留痕只有一份实现。本模块只做两件事：
- 为每个工具声明给 LLM 的参数 schema（args_schema）与中文描述（description）；
- 用 StructuredTool.from_function 暴露 LangChain 工具，供 LangGraph 节点 bind_tools / ToolNode 使用。

结构化工具内部仍走 BaseTool.run；失败按 LangChain 惯例抛异常，error 只含异常类型名，不含正文。
脱敏、授权、适当性等安全判断都在各自的领域服务，本适配层不复制、也不绕过（OQ-39）。
"""

from __future__ import annotations

from typing import Any, Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from app.ai.tools.base import BaseTool, ToolRequest

# ---------------------------------------------------------------- 参数 schema


class RagSearchArgs(BaseModel):
    """rag_search 的 LLM 可见参数。access_scopes 由调用方按角色注入（客户只查公开），不让 LLM 给。"""

    query: str = Field(description="检索用的完整问题，含上下文代词消解后的独立问句")
    collection: Literal["faq", "product", "policy"] | None = Field(
        default=None, description="只查某个知识集合；不填则三个集合都查、合并排序"
    )
    top_k: int | None = Field(default=None, ge=1, description="最多返回几条；不填用集合默认值")
    access_scopes: list[Literal["公开", "内部"]] = Field(
        default=["公开"], description="允许召回的访问范围，按调用方角色注入"
    )


class CustomerIdArgs(BaseModel):
    customer_id: int = Field(ge=1, description="客户 ID（fin_customer.id）")


class ProductIdsArgs(BaseModel):
    product_ids: list[int] = Field(min_length=1, description="产品 ID 列表（fin_product.id）")


class GraphQueryArgs(BaseModel):
    """graph_query：共同持仓、基金经理的产品、行业覆盖的产品三类查询共用一个入口。"""

    query: Literal["common_holdings", "manager_products", "industry_products"] = Field(
        description="查询类型：共同持仓 / 基金经理管的产品 / 行业下的产品"
    )
    a: int | None = Field(default=None, ge=1, description="common_holdings 的客户 A")
    b: int | None = Field(default=None, ge=1, description="common_holdings 的客户 B")
    manager: str | None = Field(default=None, description="manager_products 的基金经理姓名")
    industry: str | None = Field(default=None, description="industry_products 的行业名称")


# ---------------------------------------------------------------- 描述（给 LLM 选工具用）

TOOL_DESCRIPTIONS: dict[str, str] = {
    "rag_search": "检索财富管家知识库（高频问答、产品说明、政策法规），返回带引用的命中片段",
    "graph_customer_holdings": "穿透查询某客户的持仓：每只持仓产品所属行业（带权重）与所在市场",
    "graph_product_industry": "查询一批产品各自所属的行业（带权重）、市场和基金经理",
    "graph_suitable_products": "按图谱 SUITABLE_FOR 关系列出与某客户风险等级适配的产品；只用于展示，不做适当性判断",
    "graph_industry_distribution": "计算某客户持仓的行业分布：按市值乘行业权重汇总，占比合计 100%",
    "graph_query": "图谱多跳查询：两位客户的共同持仓、某基金经理管理的产品、某行业覆盖的产品",
}

TOOL_ARGS_SCHEMAS: dict[str, type[BaseModel]] = {
    "rag_search": RagSearchArgs,
    "graph_customer_holdings": CustomerIdArgs,
    "graph_product_industry": ProductIdsArgs,
    "graph_suitable_products": CustomerIdArgs,
    "graph_industry_distribution": CustomerIdArgs,
    "graph_query": GraphQueryArgs,
}


# ---------------------------------------------------------------- 适配


def as_structured_tool(
    tool: BaseTool,
    *,
    caller_agent: str = "",
    trace_id: str | None = None,
    args_schema: type[BaseModel] | None = None,
    description: str | None = None,
) -> StructuredTool:
    """把一个 BaseTool 包装成 LangChain StructuredTool，供 bind_tools / ToolNode 使用。

    超时、耗时统计、异常归类都在内部那次 BaseTool.run 里，不在这里重复实现。
    schema 或描述缺省时按工具名查本模块的登记表；都没登记才报错。
    """
    schema = args_schema or TOOL_ARGS_SCHEMAS.get(tool.name)
    if schema is None:
        raise RuntimeError(f"工具 {tool.name} 没有登记的 args_schema，不能用于 Function Calling")
    desc = description or TOOL_DESCRIPTIONS.get(tool.name) or tool.name

    async def _call(**kwargs: Any) -> Any:
        resp = await tool.run(
            ToolRequest(
                tool_name=tool.name,
                parameters=dict(kwargs),
                caller_agent=caller_agent,
                trace_id=trace_id,
            )
        )
        if not resp.ok:
            raise RuntimeError(f"{tool.name}: {resp.error or str(resp.status)}")
        return resp.result

    return StructuredTool.from_function(
        coroutine=_call,
        name=tool.name,
        description=desc,
        args_schema=schema,
        infer_schema=False,
    )


def bindable_tools(
    tools: list[BaseTool],
    *,
    caller_agent: str = "",
    trace_id: str | None = None,
) -> list[StructuredTool]:
    """一批 BaseTool 统一转 StructuredTool，给 ChatOpenAI.bind_tools 用。"""
    return [as_structured_tool(t, caller_agent=caller_agent, trace_id=trace_id) for t in tools]
