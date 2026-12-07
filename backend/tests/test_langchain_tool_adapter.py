"""OQ-39：langchain_adapter 把 BaseTool 包装成 LangChain StructuredTool，内部仍走 BaseTool.run。

验证代码审查提出的四组要求：
1. access_scopes 不出现在给 LLM 的 schema，LLM 传入也无效；
2. bound_params 覆盖 LLM 同名字段并从 schema 移除；before_call 授权失败原样上抛、工具不执行；
3. 结果统一 {"status", "result", "degraded_reasons"}，超时/错误不抛异常；call_records 追加留痕；
4. BaseTool.run 本身语义不变。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ValidationError

from app.ai.tools.base import BaseTool, Degraded, ToolRequest
from app.ai.tools.langchain_adapter import (
    TOOL_ARGS_SCHEMAS,
    TOOL_DESCRIPTIONS,
    CustomerIdArgs,
    RagSearchArgs,
    as_structured_tool,
    bindable_tools,
)
from app.core.exceptions import ForbiddenError


class _EchoArgs(BaseModel):
    query: str | None = None
    customer_id: int | None = None


class _QueryArgs(BaseModel):
    """不含对象标识的参数：不需要绑定或授权即可包装。"""

    query: str | None = None


class EchoTool(BaseTool):
    name = "echo_test"

    def __init__(self) -> None:
        self.executed_with: list[dict[str, Any]] = []

    async def _execute(self, parameters: dict[str, Any]) -> Any:
        self.executed_with.append(dict(parameters))
        return {"got": parameters}


class SlowTool(EchoTool):
    name = "slow_test"
    timeout_seconds = 0.05

    async def _execute(self, parameters: dict[str, Any]) -> Any:
        await asyncio.sleep(1)


class FailingTool(EchoTool):
    name = "failing_test"

    async def _execute(self, parameters: dict[str, Any]) -> Any:
        raise ValueError("boom")


class DegradingTool(EchoTool):
    name = "degrading_test"

    async def _execute(self, parameters: dict[str, Any]) -> Any:
        return Degraded(result={"rows": []}, reasons=["milvus"])


# ---------------------------------------------------------------- 基本调用与统一返回结构


async def test_invoke_returns_uniform_structure():
    tool = as_structured_tool(EchoTool(), args_schema=_QueryArgs)
    assert isinstance(tool, StructuredTool)
    out = await tool.ainvoke({"query": "赎回多久到账"})
    assert out["status"] == "success"
    assert out["result"]["got"] == {"query": "赎回多久到账"}
    assert out["degraded_reasons"] == []


async def test_timeout_returns_status_not_raises():
    out = await as_structured_tool(SlowTool(), args_schema=_QueryArgs).ainvoke({})
    assert out["status"] == "timeout" and out["result"] is None


async def test_error_returns_status_not_raises():
    out = await as_structured_tool(FailingTool(), args_schema=_QueryArgs).ainvoke({})
    assert out["status"] == "error" and out["result"] is None


async def test_degraded_carries_reasons():
    out = await as_structured_tool(DegradingTool(), args_schema=_QueryArgs).ainvoke({})
    assert out["status"] == "degraded"
    assert out["result"] == {"rows": []}
    assert out["degraded_reasons"] == ["milvus"]


async def test_call_records_appended():
    records: list[dict[str, Any]] = []
    tool = as_structured_tool(DegradingTool(), args_schema=_QueryArgs, call_records=records)
    await tool.ainvoke({})
    assert len(records) == 1
    assert records[0]["tool"] == "degrading_test"
    assert records[0]["status"] == "degraded"
    assert "execution_time_ms" in records[0]


# ---------------------------------------------------------------- 安全：bound_params 与 schema


async def test_access_scopes_not_in_schema():
    """FR-108：access_scopes 不能是给 LLM 的参数，客户经提示词注入不能选内部资料。"""
    assert "access_scopes" not in RagSearchArgs.model_fields


async def test_access_scopes_llm_input_ignored():
    """LLM 即使伪造 access_scopes 字段，也会被绑定值覆盖。"""
    echo = EchoTool()

    class RagLikeTool(EchoTool):
        name = "rag_search"  # 用登记表里的 schema：其中没有 access_scopes

    raglike = RagLikeTool()
    tool = as_structured_tool(
        raglike,
        bound_params={"access_scopes": ["公开"]},
    )
    assert "access_scopes" not in tool.args_schema.model_fields
    out = await tool.ainvoke({"query": "产品赎回规则", "access_scopes": ["内部"]})
    assert out["result"]["got"]["access_scopes"] == ["公开"]
    assert echo.executed_with == []  # 确认用的是 raglike 实例
    assert raglike.executed_with[0]["access_scopes"] == ["公开"]


async def test_bound_customer_id_overrides_llm():
    echo = EchoTool()
    tool = as_structured_tool(echo, args_schema=_EchoArgs, bound_params={"customer_id": 1195})
    assert "customer_id" not in tool.args_schema.model_fields  # 被绑定的字段从 schema 移除
    out = await tool.ainvoke({"query": "q", "customer_id": 9999})
    assert out["result"]["got"]["customer_id"] == 1195


# ---------------------------------------------------------------- 安全：before_call 授权


async def test_before_call_forbidden_propagates_and_tool_not_executed():
    echo = EchoTool()
    seen_params: list[dict[str, Any]] = []

    async def authorize(parameters: dict[str, Any]) -> None:
        seen_params.append(dict(parameters))
        raise ForbiddenError("非名下客户")

    tool = as_structured_tool(echo, args_schema=_EchoArgs, before_call=authorize)
    with pytest.raises(ForbiddenError):
        await tool.ainvoke({"query": "q", "customer_id": 9999})
    assert echo.executed_with == []  # 工具没有执行
    assert seen_params[0]["customer_id"] == 9999  # 授权拿到的是合并后的最终参数


async def test_before_call_pass_lets_tool_run():
    echo = EchoTool()
    calls: list[dict[str, Any]] = []

    async def authorize(parameters: dict[str, Any]) -> None:
        calls.append(dict(parameters))

    tool = as_structured_tool(
        echo, args_schema=_EchoArgs, before_call=authorize, bound_params={"customer_id": 1195}
    )
    out = await tool.ainvoke({"query": "q"})
    assert out["status"] == "success"
    assert calls[0]["customer_id"] == 1195  # before_call 在 bound 合并之后


# ---------------------------------------------------------------- 其他


async def test_args_not_in_schema_are_dropped():
    out = await as_structured_tool(EchoTool(), args_schema=_QueryArgs).ainvoke({"query": "q", "evil": "x"})
    assert "evil" not in out["result"]["got"]


async def test_no_schema_cannot_be_exposed():
    with pytest.raises(RuntimeError, match="args_schema"):
        as_structured_tool(EchoTool())


async def test_bindable_tools_with_registered_names():
    """登记表里的名字走批量包装；未登记工具在批量包装时报错。"""
    from app.ai.tools.graph_tools import GraphProductIndustryTool, GraphQueryTool

    records: list[dict[str, Any]] = []
    st = bindable_tools([GraphProductIndustryTool()], caller_agent="advisor", call_records=records)
    assert st[0].name == "graph_product_industry"
    with pytest.raises(RuntimeError, match="args_schema"):
        bindable_tools([EchoTool()])
    # 参数里有客户标识的工具不能批量包装：既没绑定也没授权，失败即关闭
    with pytest.raises(RuntimeError, match="before_call"):
        bindable_tools([GraphQueryTool()])


async def test_object_id_fields_require_binding_or_authorization():
    from app.ai.tools.graph_tools import GraphCustomerHoldingsTool

    with pytest.raises(RuntimeError, match="customer_id"):
        as_structured_tool(GraphCustomerHoldingsTool())
    as_structured_tool(GraphCustomerHoldingsTool(), bound_params={"customer_id": 1195})  # 绑定即可

    async def authorize(params: dict[str, Any]) -> None:
        return None

    as_structured_tool(GraphCustomerHoldingsTool(), before_call=authorize)  # 或授权


async def test_base_tool_run_semantics_unchanged():
    """BaseTool.run 的对外协议不变（调用方仍按 status / degraded 处理）。"""
    resp = await DegradingTool().run(ToolRequest(tool_name="degrading_test"))
    assert resp.ok and resp.degraded_reasons == ["milvus"]
    resp = await FailingTool().run(ToolRequest(tool_name="failing_test"))
    assert not resp.ok and resp.error == "ValueError"


# ---------------------------------------------------------------- 真实工具登记


def test_all_real_tools_registered():
    """rag_search 与 5 个图谱工具都有 schema 和中文描述，LangGraph 迁移时可直接 bind。"""
    expected = {
        "rag_search",
        "graph_customer_holdings",
        "graph_product_industry",
        "graph_suitable_products",
        "graph_industry_distribution",
        "graph_query",
    }
    assert expected <= TOOL_ARGS_SCHEMAS.keys()
    assert expected <= TOOL_DESCRIPTIONS.keys()
    for name in expected:
        assert TOOL_DESCRIPTIONS[name].strip(), name


async def test_schema_validation_rejects_bad_input():
    with pytest.raises(ValidationError):
        CustomerIdArgs(customer_id=0)
    with pytest.raises(ValidationError):
        CustomerIdArgs(customer_id=-1)
