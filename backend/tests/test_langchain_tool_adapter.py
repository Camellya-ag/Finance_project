"""OQ-39：langchain_adapter 把 BaseTool 包装成 LangChain StructuredTool，内部仍走 BaseTool.run。

验证：ainvoke 走通、schema 校验生效、超时/错误/降级语义与 BaseTool.run 一致、
未登记 schema 的工具拒绝暴露、rag_search 与图谱工具都已登记。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ValidationError

from app.ai.tools.base import BaseTool, Degraded, ToolRequest
from app.ai.tools.langchain_adapter import TOOL_ARGS_SCHEMAS, TOOL_DESCRIPTIONS, as_structured_tool, bindable_tools


class _EchoArgs(BaseModel):
    # StructuredTool 按 schema 校验入参，schema 外的键不会传进来（真实工具的入参约束靠 args_schema 生效）
    query: str | None = None


class EchoTool(BaseTool):
    name = "echo_test"

    async def _execute(self, parameters: dict[str, Any]) -> Any:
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


async def test_structured_tool_invokes_through_run():
    tool = as_structured_tool(EchoTool(), args_schema=_EchoArgs, caller_agent="customer", trace_id="t1")
    assert isinstance(tool, StructuredTool)
    assert tool.name == "echo_test"
    result = await tool.ainvoke({"query": "赎回多久到账"})
    assert result == {"got": {"query": "赎回多久到账"}}


async def test_args_not_in_schema_are_dropped():
    """schema 外的键经校验后不带进 parameters，入参约束统一在 schema 层生效。"""
    tool = as_structured_tool(EchoTool(), args_schema=_EchoArgs)
    result = await tool.ainvoke({"query": "q", "evil": "x"})
    assert "evil" not in result["got"]


async def test_structured_tool_timeout_raises():
    tool = as_structured_tool(SlowTool(), args_schema=_EchoArgs)
    with pytest.raises(RuntimeError, match="slow_test"):
        await tool.ainvoke({})


async def test_structured_tool_error_raises_type_only():
    tool = as_structured_tool(FailingTool(), args_schema=_EchoArgs)
    with pytest.raises(RuntimeError, match="ValueError") as excinfo:
        await tool.ainvoke({})
    assert "boom" not in str(excinfo.value)  # 错误正文不外带，只有异常类型名


async def test_structured_tool_degraded_returns_result():
    tool = as_structured_tool(DegradingTool(), args_schema=_EchoArgs)
    assert await tool.ainvoke({}) == {"rows": []}


async def test_no_schema_cannot_be_exposed():
    with pytest.raises(RuntimeError, match="args_schema"):
        as_structured_tool(EchoTool())


async def test_bindable_tools_with_registered_names():
    """登记表里的名字走批量包装；未登记工具在批量包装时报错。"""
    from app.ai.tools.graph_tools import GraphQueryTool

    # graph_query 已登记，不需要传 schema
    st = bindable_tools([GraphQueryTool()], caller_agent="advisor")
    assert st[0].name == "graph_query"
    # echo_test 未登记
    with pytest.raises(RuntimeError, match="args_schema"):
        bindable_tools([EchoTool()])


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
    from app.ai.tools.langchain_adapter import CustomerIdArgs

    with pytest.raises(ValidationError):
        CustomerIdArgs(customer_id=0)
    with pytest.raises(ValidationError):
        CustomerIdArgs(customer_id=-1)
