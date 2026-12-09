"""投顾子图（OQ-39）：4 类意图各走自己的节点、持仓分析的图谱工具 customer_id 固定为已授权客户、
对比分析里点名的非名下客户 403。

子图单独编译后直接运行（stream_mode="updates" 拿到经过的节点），骨架的授权已在 test_advisor_agent.py 覆盖。
图库用记录参数的假客户端（SpyGraph，所有查询返回空），不需要真实 Neo4j；客户、持仓、画像用已提交的种子数据，
没导入时 skip。LLM 用 tests/chat 的假实现，不联网。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from typing import Any

import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.ai.agents.advisor import AdvisorAgent
from app.ai.agents.base import AgentContext, AgentRequest, IntentResult
from app.ai.workflows.advisor_graph import (
    DIST_TOOL,
    HOLDINGS_TOOL,
    build_advisor_graph,
    holdings_tools,
    route_entry,
)
from app.ai.workflows.base_graph import AgentRun
from app.core.exceptions import ForbiddenError
from app.core.security.principal import principal_from_user
from tests.advisor.conftest import ask, new_sid

pytestmark = pytest.mark.db


class SpyGraph:
    """假 Neo4j 客户端：记录每次查询的参数，一律返回空结果。"""

    def __init__(self) -> None:
        self.params: list[dict[str, Any]] = []

    async def read(self, query: str, **params: Any) -> list[dict[str, Any]]:
        self.params.append(params)
        return []

    async def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _scripts(llm, retriever):
    llm.script({"持仓集中": ("持仓分析", 0.93), "共同持仓": ("对比分析", 0.9)})


def _ctx(db, user, *, customer_id: int | None, intent: str, graph=None, message: str = "问题") -> AgentContext:
    req = AgentRequest(
        session_id=new_sid(), message=message, principal=principal_from_user(user), customer_id=customer_id, trace_id="trace-g"
    )
    ctx = AgentContext(request=req, db=db, stream=False, agent=AdvisorAgent(graph_client=graph))
    ctx.intent = IntentResult(name=intent, confidence=0.95)
    return ctx


async def _run_subgraph(ctx: AgentContext) -> tuple[list[str], dict[str, Any]]:
    """单独运行投顾子图，返回经过的节点和最终的 HandlerResult。"""
    graph = build_advisor_graph().compile()
    path: list[str] = []
    result = None
    async for update in graph.astream(
        {"message": ctx.message, "intent": ctx.intent, "intent_name": ctx.intent.name, "needs_clarify": False},
        context=AgentRun(ctx=ctx),
        stream_mode="updates",
    ):
        for node, out in update.items():
            path.append(node)
            if out and out.get("result") is not None:
                result = out["result"]
    return path, result


# -- 4 个分支各 1 个 ---------------------------------------------------------------------
async def test_recommend_branch(db_session, seed, llm):
    ctx = _ctx(db_session, seed.users["advisor_zhou"], customer_id=seed.customer_b, intent="产品推荐", graph=SpyGraph())
    path, result = await _run_subgraph(ctx)
    assert path == ["resolve_customer", "recommend", "generate"]
    assert result.extras["recommendations"] and {r["risk_level"] for r in result.extras["recommendations"]} == {"R1"}
    assert "reasoning" in result.extras and "risk_alert_notice" in result.extras


async def test_holdings_branch(db_session, seed, llm):
    ctx = _ctx(db_session, seed.users["advisor_li"], customer_id=seed.customer_a, intent="持仓分析", graph=SpyGraph())
    path, result = await _run_subgraph(ctx)
    assert path == ["resolve_customer", "holdings", "generate"]
    from sqlalchemy import func, select

    from app.model.entities import FinHoldings

    held = (await db_session.scalars(
        select(func.count()).select_from(FinHoldings).where(
            FinHoldings.customer_id == seed.customer_a, FinHoldings.status == "持有中"
        )
    )).one()
    assert len(result.extras["holdings"]) == held and result.extras["industry_distribution"] == []
    assert [c["tool"] for c in ctx.tool_calls] == [DIST_TOOL]  # 没有行业分布就不再查市场穿透


async def test_allocation_branch(db_session, seed, llm):
    ctx = _ctx(db_session, seed.users["advisor_li"], customer_id=seed.customer_a, intent="资产配置", graph=SpyGraph())
    path, result = await _run_subgraph(ctx)
    assert path == ["resolve_customer", "allocation", "generate"]
    assert result.extras["allocation"]["risk_level_code"] == "C4"


async def test_compare_branch(db_session, seed, llm):
    ctx = _ctx(db_session, seed.users["admin"], customer_id=None, intent="对比分析", graph=SpyGraph(), message="王建国和陈秀兰有什么共同持仓")
    path, result = await _run_subgraph(ctx)
    assert path == ["compare", "generate"]
    assert len(result.extras["entities"]["customers"]) == 2


async def test_missing_customer_stops_before_fact_nodes(db_session, seed, llm):
    ctx = _ctx(db_session, seed.users["advisor_li"], customer_id=None, intent="产品推荐", graph=SpyGraph(), message="给他推荐产品")
    path, result = await _run_subgraph(ctx)
    assert path == ["resolve_customer"] and "customer_id" in result.text
    assert llm.main.generate_calls == []


async def test_unknown_intent_routes_to_reject_fail_closed(db_session, seed, llm):
    assert {i: route_entry({"intent": IntentResult(i, 0.9)}) for i in ("产品推荐", "持仓分析", "资产配置", "对比分析", "写操作")} == {
        "产品推荐": "resolve_customer",
        "持仓分析": "resolve_customer",
        "资产配置": "resolve_customer",
        "对比分析": "compare",
        "写操作": "reject",
    }
    ctx = _ctx(db_session, seed.users["admin"], customer_id=seed.customer_a, intent="写操作")
    with pytest.raises(ForbiddenError):
        await _run_subgraph(ctx)


# -- 持仓分析：customer_id 固定为已授权客户 -------------------------------------------------
async def test_holdings_tools_ignore_llm_customer_id(db_session, seed):
    spy = SpyGraph()
    ctx = _ctx(db_session, seed.users["advisor_li"], customer_id=seed.customer_a, intent="持仓分析", graph=spy)
    tools = holdings_tools(ctx, seed.customer_a)
    other = seed.customer_b  # 不在李明哲名下
    for name in (DIST_TOOL, HOLDINGS_TOOL):
        # 给 LLM 的参数 schema 里根本没有 customer_id
        assert "customer_id" not in convert_to_openai_tool(tools[name])["function"]["parameters"].get("properties", {})
        # LLM 给出的 tool_call 带了别的客户：工具实际收到的仍是已授权客户
        msg = await tools[name].ainvoke(
            {"name": name, "args": {"customer_id": other}, "id": f"call-{name}", "type": "tool_call"}
        )
        assert msg.tool_call_id == f"call-{name}"
    assert [p["cid"] for p in spy.params] == [seed.customer_a, seed.customer_a]
    assert [c["tool"] for c in ctx.tool_calls] == [DIST_TOOL, HOLDINGS_TOOL]  # 调用记录进归档的 tool_calls


async def test_holdings_end_to_end_queries_only_authorized_customer(db_session, seed, llm):
    spy = SpyGraph()
    r = await ask(db_session, seed.users["advisor_li"], "该客户的持仓集中在哪些行业", customer_id=seed.customer_a, graph_client=spy)
    assert r.intent == "持仓分析" and spy.params
    assert {p["cid"] for p in spy.params} == {seed.customer_a}


# -- 对比分析：点名的非名下客户 403 -------------------------------------------------------
async def test_compare_with_named_customer_not_under_advisor_is_403(db_session, seed, llm, broken_neo4j):
    # 陈秀兰在周雨桐名下：李明哲点到她，逐个 authorize 时被拒（OQ-50 后按真实姓名）
    with pytest.raises(ForbiddenError):
        await ask(db_session, seed.users["advisor_li"], "陈秀兰和李伟有什么共同持仓", graph_client=broken_neo4j)
    with pytest.raises(ForbiddenError):  # 请求里指定的是名下客户，问题里另点一位非名下客户
        await ask(db_session, seed.users["advisor_li"], "和陈秀兰有什么共同持仓", customer_id=seed.customer_a, graph_client=broken_neo4j)
    assert llm.main.generate_calls == []


# -- 对比分析：指代解析与共同持仓交集（验收修复 2026-12-09，题 10） -------------------------
class CoHolderSpyGraph(SpyGraph):
    """SpyGraph 加 co_holders 假数据：张晓明（在李明哲名下）与王建国共同持有两款产品，
    陈秀兰（不在李明哲名下）也共同持有一款——用来验证授权过滤。"""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        super().__init__()
        self.rows = rows

    async def read(self, query: str, **params: Any) -> list[dict[str, Any]]:
        self.params.append(params)
        if "b.customer_id <> $cid" in query:
            return self.rows
        return []


async def test_compare_this_customer_deictic_resolves_to_request_customer(db_session, seed, llm):
    # "这位客户"没有点名任何客户：应解析为请求里指定的客户（骨架已授权），不再答"没有识别到要对比的客户"
    spy = CoHolderSpyGraph([])
    ctx = _ctx(db_session, seed.users["advisor_li"], customer_id=seed.customer_a, intent="对比分析",
               graph=spy, message="这位客户和哪些客户有共同持仓？")
    path, result = await _run_subgraph(ctx)
    assert path == ["compare", "generate"]
    assert result.extras["entities"]["customers"] == ["王建国"]
    prompt = llm.main.generate_calls[-1]
    evidence_text = " ".join(m["content"] for m in prompt)
    assert "没有其他客户" in evidence_text  # 空图：如实说明没有共同持仓，而不是答非所问


async def test_compare_co_holders_filtered_by_authorization(db_session, seed, llm):
    zx = seed.users["zhangxiaoming"]  # 张晓明在李明哲名下
    rows = [
        {"customer_id": zx.id, "products": ["XX稳健增利债券A", "XX短债优选债券A"]},
        {"customer_id": seed.customer_b, "products": ["XX稳健增利债券A"]},  # 陈秀兰不在李明哲名下：必须被过滤
    ]
    spy = CoHolderSpyGraph(rows)
    ctx = _ctx(db_session, seed.users["advisor_li"], customer_id=seed.customer_a, intent="对比分析",
               graph=spy, message="这位客户和哪些客户有共同持仓？")
    _, result = await _run_subgraph(ctx)
    prompt = llm.main.generate_calls[-1]
    evidence_text = " ".join(m["content"] for m in prompt)
    # 姓名送出前换成占位符（架构 4.10 脱敏），证据里出现的是 <CUST_n> 加共同持有的产品名
    assert "共同持有XX稳健增利债券A、XX短债优选债券A" in evidence_text
    # 授权过滤：非名下的陈秀兰不能出现——证据里只有张晓明这一条共同持仓记录（"，共同持有"是拼接格式）
    assert evidence_text.count("，共同持有") == 1


async def test_compare_non_deictic_message_does_not_inject_request_customer(db_session, seed, llm):
    # 问题里没有"这位客户"这类指代（问的是基金经理）：请求里的 customer_id 不能被误当成对比对象
    spy = CoHolderSpyGraph([])
    ctx = _ctx(db_session, seed.users["advisor_li"], customer_id=seed.customer_a, intent="对比分析",
               graph=spy, message="李明哲这位基金经理还管理哪些产品")
    _, result = await _run_subgraph(ctx)
    assert "王建国" not in result.extras["entities"]["customers"]
