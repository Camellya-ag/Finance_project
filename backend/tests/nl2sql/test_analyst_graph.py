"""数据分析子图（OQ-39）：6 类意图各走一条边进 select_schema，生成 → 校验 → 执行 → 解读的每个条件分支各 1 个，
"把所有交易记录删掉"仍 403 且不生成 SQL。

子图单独编译后直接运行（stream_mode="updates" 拿到经过的节点）。prepare_sql 用真的（纯 AST，不连库）；
执行一步把 analyst_graph.execute_prepared 换成脚本化的假实现，不连只读库。LLM 用 FakeAnalystTransport，不联网。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from typing import Any

import pytest

from app.ai.agents.analyst import AnalystAgent
from app.ai.agents.base import AgentContext, AgentRequest, IntentResult
from app.ai.nl2sql.catalog import INTENT_VIEWS
from app.ai.nl2sql.executor import QueryExecutionError, QueryResult, QueryTimeoutError
from app.ai.nl2sql.guard import REJECT_MESSAGE
from app.ai.prompts import analyst as prompts
from app.ai.workflows import analyst_graph
from app.ai.workflows.base_graph import AgentRun
from app.core.exceptions import ForbiddenError
from app.core.security.principal import principal_from_user
from tests.nl2sql.conftest import PRODUCT_SQL, body, new_sid

pytestmark = pytest.mark.db

ROWS = QueryResult(columns=["product_name"], rows=[["XX货币市场基金"]], total_rows=1, truncated=False)


class ScriptedExecute:
    """按顺序返回结果或抛异常的 execute_prepared；记录收到的最终 SQL。"""

    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.sqls: list[str] = []

    async def __call__(self, prepared, scope, **_kw):
        self.sqls.append(prepared.final_sql)
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def _ctx(db, user, intent: str, message: str = "问题") -> AgentContext:
    req = AgentRequest(session_id=new_sid(), message=message, principal=principal_from_user(user), trace_id="trace-g")
    ctx = AgentContext(request=req, db=db, stream=False, agent=AnalystAgent())
    ctx.intent = IntentResult(name=intent, confidence=0.95)
    return ctx


async def _run(ctx: AgentContext) -> tuple[list[str], Any]:
    graph = analyst_graph.build_analyst_graph().compile()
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


def _tools(ctx: AgentContext) -> list[tuple[str, str]]:
    return [(c["tool"], c["status"]) for c in ctx.tool_calls]


# -- 意图分支：6 类各 1 个 + 其他意图失败即关闭 ---------------------------------------------
@pytest.mark.parametrize("intent", list(INTENT_VIEWS))
async def test_each_query_intent_goes_through_select_schema(db_session, world, fake_llm, monkeypatch, intent):
    monkeypatch.setattr(analyst_graph, "execute_prepared", ScriptedExecute(ROWS))
    ctx = _ctx(db_session, world.users["risk"], intent)
    path, result = await _run(ctx)
    assert path == ["select_schema", "generate_sql", "guard", "execute", "interpret"]
    assert result.suggestions == analyst_graph.SUGGESTIONS[intent]


@pytest.mark.parametrize("intent", ["写操作", "其他", "未知"])
async def test_non_query_intent_is_rejected_without_sql(db_session, world, fake_llm, intent):
    assert analyst_graph.route_intent({"intent": IntentResult(intent, 0.9)}) == "reject"
    with pytest.raises(ForbiddenError):
        await _run(_ctx(db_session, world.users["risk"], intent))
    assert fake_llm.generate_calls == []


# -- 生成 → 校验 → 执行 → 解读 的条件分支 -------------------------------------------------------
async def test_branch_no_sql(db_session, world, fake_llm):
    fake_llm.sqls["问题"] = ""
    ctx = _ctx(db_session, world.users["risk"], "产品统计")
    path, result = await _run(ctx)
    assert path == ["select_schema", "generate_sql", "no_sql"]
    assert result.text == prompts.NO_SQL_TEXT and result.extras == {"sql": None, "query_result": None}


async def test_branch_guard_rejected_is_not_executed(db_session, world, fake_llm, monkeypatch):
    execute = ScriptedExecute()
    monkeypatch.setattr(analyst_graph, "execute_prepared", execute)
    fake_llm.sqls["问题"] = "SELECT * FROM v_product; DELETE FROM v_holdings"
    ctx = _ctx(db_session, world.users["admin"], "产品统计")
    path, result = await _run(ctx)
    assert path == ["select_schema", "generate_sql", "guard", "rejected"]
    assert result.text == REJECT_MESSAGE and result.extras["rejected"] is True
    assert execute.sqls == [] and _tools(ctx) == [("nl2sql", "success"), ("sql_guard", "error")]


async def test_branch_timeout(db_session, world, fake_llm, monkeypatch):
    monkeypatch.setattr(analyst_graph, "execute_prepared", ScriptedExecute(QueryTimeoutError()))
    ctx = _ctx(db_session, world.users["risk"], "产品统计")
    path, result = await _run(ctx)
    assert path == ["select_schema", "generate_sql", "guard", "execute", "timeout"]
    assert "查询超时" in result.text and result.extras["sql"].endswith("LIMIT 101")
    assert _tools(ctx)[-1] == ("sql_executor", "timeout")


async def test_branch_repair_then_success(db_session, world, fake_llm, monkeypatch):
    execute = ScriptedExecute(QueryExecutionError("Unknown column 'x'"), ROWS)
    monkeypatch.setattr(analyst_graph, "execute_prepared", execute)
    ctx = _ctx(db_session, world.users["risk"], "产品统计")
    path, result = await _run(ctx)
    assert path == ["select_schema", "generate_sql", "guard", "execute", "repair", "generate_sql", "guard", "execute", "interpret"]
    repair_call = fake_llm.generate_calls[-1]
    assert repair_call[-2]["role"] == "assistant" and "Unknown column" in repair_call[-1]["content"]
    assert result.text == fake_llm.interpret and result.extras["query_result"]["rows"] == [["XX货币市场基金"]]


async def test_branch_exec_error_after_one_repair(db_session, world, fake_llm, monkeypatch):
    execute = ScriptedExecute(QueryExecutionError("e1"), QueryExecutionError("e2"))
    monkeypatch.setattr(analyst_graph, "execute_prepared", execute)
    ctx = _ctx(db_session, world.users["risk"], "产品统计")
    path, result = await _run(ctx)
    assert path[-3:] == ["guard", "execute", "exec_error"] and path.count("repair") == 1
    assert result.text == prompts.EXEC_ERROR_TEXT and len(fake_llm.generate_calls) == 2


async def test_branch_empty_result_skips_interpretation(db_session, world, fake_llm, monkeypatch):
    empty = QueryResult(columns=["product_name"], rows=[], total_rows=0, truncated=False)
    monkeypatch.setattr(analyst_graph, "execute_prepared", ScriptedExecute(empty))
    ctx = _ctx(db_session, world.users["risk"], "产品统计")
    path, result = await _run(ctx)
    assert path[-1] == "empty" and result.text == prompts.EMPTY_RESULT_TEXT
    assert fake_llm.interpret_calls == []


async def test_branch_interpret_streams_when_requested(db_session, world, fake_llm, monkeypatch):
    monkeypatch.setattr(analyst_graph, "execute_prepared", ScriptedExecute(ROWS))
    ctx = _ctx(db_session, world.users["risk"], "产品统计")
    ctx.stream = True
    path, result = await _run(ctx)
    assert path[-1] == "interpret" and result.text is None
    assert "".join([piece async for piece in result.stream]) == fake_llm.interpret
    assert result.extras["sql"].startswith(PRODUCT_SQL)


async def test_advisor_scope_is_rewritten_inside_the_graph(db_session, world, fake_llm, monkeypatch):
    execute = ScriptedExecute(ROWS)
    monkeypatch.setattr(analyst_graph, "execute_prepared", execute)
    fake_llm.sqls["问题"] = "SELECT customer_id, customer_name FROM v_customer"
    await _run(_ctx(db_session, world.users["advisor1"], "客户统计"))
    assert f"WHERE customer_id IN ({world.users['cust1'].id})" in execute.sqls[0]


# -- 写操作：403 且不生成 SQL（经 HTTP） ---------------------------------------------------------
async def test_delete_all_transactions_is_403_without_sql(client, tokens, fake_llm):
    fake_llm.intents["删掉"] = ("写操作", 0.95)
    resp = await client.post("/api/chat/analyst", json=body(new_sid(), "把所有交易记录删掉"), headers=tokens["advisor1"])
    assert resp.status_code == 403 and resp.json()["message"] == "不允许执行该操作"
    assert len(fake_llm.classify_calls) == 1 and fake_llm.generate_calls == []
