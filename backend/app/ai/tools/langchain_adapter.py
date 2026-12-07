"""BaseTool → LangChain StructuredTool 适配层（OQ-39，架构 4.12）。

工具实现（`graph_tools.py`、`rag_search.py`）保持原样：调用方仍走 BaseTool.run，
超时、耗时统计、异常归类只有一份实现。本模块只做两件事：
- 为每个工具声明给 LLM 的参数 schema（args_schema）与中文描述（description）；
- 用 StructuredTool.from_function 暴露 LangChain 工具，供 LangGraph 节点 bind_tools / ToolNode 使用。

安全规则（必须遵守，FR-108 与对象级授权）：
- 凡是由 LLM 提供的客户或对象标识（customer_id、a、b 等）或访问范围（access_scopes），
  调用方必须用 bound_params 固定、或用 before_call 授权，二选一，不能都不做。
  LLM 不受信任：它填的对象标识可能越权，它填的 access_scopes 可能把内部资料放给外部角色。
- bound_params 在 LLM 参数之后合并、服务端值优先（LLM 传了同名字段也被覆盖），
  被绑定的字段同时从给 LLM 的 schema 里去掉，LLM 根本看不到这些参数。
- before_call 用合并后的最终参数调用，抛出的 ForbiddenError 等业务异常原样向上抛，此时工具不执行。
  适配层本身不做授权判断：授权只在 policy.authorize，这里只给调用方一个强制注入点。

结果统一为 {"status", "result", "degraded_reasons"}：成功、降级、超时、错误同构，
降级原因能带到响应的 degraded 字段；不向外抛工具异常（before_call 的业务异常除外）。
每次调用把 ToolResponse.to_call_record 追加进调用方传入的 call_records，给归档的 tool_calls 用（NFR-05）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, create_model

from app.ai.tools.base import BaseTool, ToolRequest
from app.ai.tracing import trace_span

# ---------------------------------------------------------------- 参数 schema
# 注意：schema 只放给 LLM 的参数。access_scopes 这类按角色注入的参数不出现在任何 schema 里，
# 由调用方用 bound_params 固定，防止 LLM（经提示词注入）越权选范围。


class RagSearchArgs(BaseModel):
    """rag_search 的 LLM 可见参数。access_scopes 由调用方按角色注入（客户只查公开），不在此列。"""

    query: str = Field(description="检索用的完整问题，含上下文代词消解后的独立问句")
    collection: Literal["faq", "product", "policy"] | None = Field(
        default=None, description="只查某个知识集合；不填则三个集合都查、合并排序"
    )
    top_k: int | None = Field(default=None, ge=1, description="最多返回几条；不填用集合默认值")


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

# 这些参数指向某个客户或对象，由 LLM 填写时必须过对象级授权（见 as_structured_tool）
OBJECT_ID_FIELDS: frozenset[str] = frozenset({"customer_id", "a", "b"})

TOOL_ARGS_SCHEMAS: dict[str, type[BaseModel]] = {
    "rag_search": RagSearchArgs,
    "graph_customer_holdings": CustomerIdArgs,
    "graph_product_industry": ProductIdsArgs,
    "graph_suitable_products": CustomerIdArgs,
    "graph_industry_distribution": CustomerIdArgs,
    "graph_query": GraphQueryArgs,
}


# ---------------------------------------------------------------- 适配


def _schema_without(schema: type[BaseModel], excluded: set[str]) -> type[BaseModel]:
    """派生一个不含 excluded 字段的模型：被 bound_params 绑定的参数不给 LLM 看。"""
    kept = {
        name: (field.annotation, field)
        for name, field in schema.model_fields.items()
        if name not in excluded
    }
    return create_model(f"{schema.__name__}Bound", **kept)


def as_structured_tool(
    tool: BaseTool,
    *,
    caller_agent: str = "",
    trace_id: str | None = None,
    args_schema: type[BaseModel] | None = None,
    description: str | None = None,
    bound_params: dict[str, Any] | None = None,
    before_call: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    call_records: list[dict[str, Any]] | None = None,
) -> StructuredTool:
    """把一个 BaseTool 包装成 LangChain StructuredTool，供 bind_tools / ToolNode 使用。

    - bound_params：服务端固定参数，在 LLM 参数之后合并、服务端值优先；同名字段从给 LLM 的
      schema 里去掉。access_scopes、已授权的对象标识都应该走这里固定。
    - before_call：tool.run 之前用合并后的最终参数调用，抛出的业务异常原样向上抛、工具不执行。
      调用方在这里跑 policy.authorize（对 customer_id、a、b 逐个授权）。
    - call_records：每次调用追加 ToolResponse.to_call_record，给归档的 tool_calls 用。
    - 结果统一为 {"status", "result", "degraded_reasons"}，超时与错误也不抛异常。
    """
    schema = args_schema or TOOL_ARGS_SCHEMAS.get(tool.name)
    if schema is None:
        raise RuntimeError(f"工具 {tool.name} 没有登记的 args_schema，不能用于 Function Calling")
    desc = description or TOOL_DESCRIPTIONS.get(tool.name) or tool.name
    bound = dict(bound_params or {})
    # 失败即关闭：schema 里有 LLM 可填的对象标识时，必须用 bound_params 固定或用 before_call 授权（OQ-39）
    exposed_ids = (OBJECT_ID_FIELDS & set(schema.model_fields)) - set(bound)
    if exposed_ids and before_call is None:
        raise RuntimeError(
            f"工具 {tool.name} 的参数 {sorted(exposed_ids)} 由 LLM 提供，必须用 bound_params 固定或传 before_call 授权"
        )
    if bound:
        schema = _schema_without(schema, set(bound))

    async def _call(**kwargs: Any) -> dict[str, Any]:
        # 服务端固定值覆盖 LLM 给的同名字段：LLM 传了也无效。
        # 过滤 None：schema 可选字段没填时会以 None 默认值进来，本系统约定 None 与缺省同义
        parameters = {k: v for k, v in {**kwargs, **bound}.items() if v is not None}
        if before_call is not None:
            await before_call(parameters)  # 授权失败原样上抛，工具不执行
        kind = "graph" if tool.name.startswith("graph_") else "tool"
        safe_params = {k: parameters[k] for k in ("collection", "top_k", "product_ids") if k in parameters}
        with trace_span("工具调用", kind, {"tool": tool.name, "parameters": safe_params}) as attrs:
            resp = await tool.run(
                ToolRequest(
                    tool_name=tool.name,
                    parameters=parameters,
                    caller_agent=caller_agent,
                    trace_id=trace_id,
                )
            )
            attrs.update(status=str(resp.status), execution_time_ms=resp.execution_time_ms)
        if call_records is not None:
            call_records.append(resp.to_call_record(tool.name))
        return {
            "status": str(resp.status),
            "result": resp.result,
            "degraded_reasons": list(resp.degraded_reasons),
        }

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
    call_records: list[dict[str, Any]] | None = None,
) -> list[StructuredTool]:
    """一批 BaseTool 统一转 StructuredTool。不带 bound_params / before_call，
    只适合不需要对象级授权的工具；参数里有客户标识的工具在这里会直接报错（失败即关闭），
    要逐个用 as_structured_tool 绑定或授权。"""
    return [
        as_structured_tool(t, caller_agent=caller_agent, trace_id=trace_id, call_records=call_records) for t in tools
    ]
