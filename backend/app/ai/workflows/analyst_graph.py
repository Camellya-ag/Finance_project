"""数据分析 Agent（NL2SQL）的处理子图（OQ-39，架构 3.2、4.3）。

挂在骨架图的 handle 处（AnalystAgent.build_handler_graph）。进来时意图分类、低置信追问、授权都已由骨架完成：
"写操作"意图要求 nl2sql.write，没有任何角色持有，在骨架的 authorize 节点就 403，根本到不了这里，也不生成 SQL。
节点与条件边：

    START ─┬─ 6 类查询意图（持仓、收益、交易、客户统计、产品统计、工单）→ select_schema
           └─ 其他 → reject（ForbiddenError，失败即关闭）
    select_schema → generate_sql
    generate_sql ─┬─ 没有 SQL → no_sql → END
                  └─ guard
    guard ─┬─ sql_guard 拒绝 → rejected → END（"不允许执行该操作"，不修正、不执行）
           └─ execute
    execute ─┬─ 超时 → timeout → END
             ├─ 执行出错且是第一次 → repair → generate_sql（让 LLM 修正一次）
             ├─ 执行出错且已修正过 → exec_error → END
             ├─ 结果为空 → empty → END（固定话术，不调 LLM）
             └─ 有结果 → interpret → END

- select_schema：行范围（resolve_row_scope；请求指定客户时只收窄、不放宽），按意图只注入相关视图的说明（≤3 张）
  和 4 条 few-shot。
- generate_sql：GENERATE_PROMPT | ctx.llm.chat_model(json_mode=True)。问题里的客户姓名换成 <CUST_n> 占位符，
  返回的 SQL 已由 LLM 客户端还原，再交给 guard，所以还原进 SQL 的值同样受校验约束。
- guard / execute：只调用 app/ai/nl2sql/pipeline.py 的 prepare_sql、execute_prepared。校验、行范围改写、限行、
  复检、只读执行、缓存都在那里，这里不另写判断。
- interpret：只把前 10 行和总行数给 LLM（FR-304），送出前客户姓名、证件、手机、银行卡换成占位符；
  INTERPRET_PROMPT | chat_model()，流式时逐块产出。
- tool_calls 记录 nl2sql、sql_guard、sql_executor 三步的状态与耗时，顺序与改造前一致。
- 内部员工（只能查汇总，OQ-38）：不能指定客户；意图的主视图不在其白名单（工单）时 403；生成 SQL 的提示词
  多一段 ANALYST_RULES，few-shot 只保留能通过聚合校验的；聚合校验本身在 prepare_sql 里强制，被拒时回复
  "内部员工只能查询汇总统计，不能查看单个客户明细"，不执行 SQL。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator
from functools import cache
from typing import TYPE_CHECKING, Any, Literal

from langchain_core.output_parsers import JsonOutputParser
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from sqlalchemy import func, select
from sqlglot import exp

from app.ai.agents.base import AgentContext, HandlerResult, history_as_messages
from app.ai.nl2sql.aggregate_guard import AggregateRejectedError, enforce_aggregate
from app.ai.nl2sql.catalog import INTENT_VIEWS, VIEW_DDL, requires_aggregate, views_for_role
from app.ai.nl2sql.executor import QueryExecutionError, QueryResult, QueryTimeoutError
from app.ai.nl2sql.guard import REJECT_MESSAGE, SqlRejectedError, check_sql
from app.ai.nl2sql.pipeline import PreparedQuery, execute_prepared, prepare_sql
from app.ai.nl2sql.scope import RowScope, resolve_row_scope
from app.ai.prompts import analyst as prompts
from app.ai.tracing import trace_span
from app.ai.workflows.base_graph import AgentGraphState, AgentRun
from app.core.config import get_settings
from app.core.exceptions import ForbiddenError
from app.core.mask import mask_text
from app.core.security.audit import audit
from app.model.entities import SysUser
from app.model.enums import RoleCode

if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage
    from langchain_core.prompts import ChatPromptTemplate

logger = logging.getLogger("app.agent.analyst")

HISTORY_MESSAGES = 4
INTERPRET_ROWS = 10  # 解读只给 LLM 前 10 行（FR-304）
MAX_REPAIRS = 1  # 执行出错时让 LLM 修正的次数
_MAX_CELL_CHARS = 60

SUGGESTIONS = {
    "持仓": ["持仓市值最高的 5 位客户", "各类型产品的持仓市值分布"],
    "收益": ["哪些持仓目前是亏损的？", "各产品类型的平均收益率"],
    "交易": ["最近 30 天的申购总金额", "各交易类型的笔数和金额"],
    "客户统计": ["各风险等级的客户有多少？", "风评已经过期的客户"],
    "产品统计": ["各类型产品各有多少只？", "预期收益率最高的 5 只在售产品"],
    "工单": ["各状态的工单有多少？", "还没完成的紧急工单"],
}
# 内部员工只能问汇总，推荐问题也只给汇总类的
AGGREGATE_SUGGESTIONS = {
    "持仓": ["各类型产品的持仓市值分布", "持仓客户数和持仓总市值"],
    "收益": ["各产品类型的平均收益率", "整体浮动盈亏合计多少？"],
    "交易": ["最近 30 天的申购总金额", "各交易类型的笔数和金额"],
    "客户统计": ["各风险等级的客户有多少？", "各客户等级的平均总资产"],
    "产品统计": ["各类型产品各有多少只？", "持有人数最多的 3 只产品"],
}


@cache
def aggregate_few_shots(intent: str, role: RoleCode) -> tuple[tuple[str, str], ...]:
    """只能查汇总的角色：few-shot 只保留能通过 sql_guard 和聚合校验的那几条，避免示范被拒的明细查询。"""
    kept = []
    for question, sql in prompts.FEW_SHOTS.get(intent, []):
        try:
            enforce_aggregate(check_sql(sql, views_for_role(role)))
        except SqlRejectedError:
            continue
        kept.append((question, sql))
    return tuple(kept)


class AnalystState(AgentGraphState, total=False):
    scope: RowScope  # 本次查询的行范围
    schema_inputs: dict[str, str]  # 生成 SQL 提示词的 ddl、examples
    repair_messages: list[dict[str, str]]  # 修正时追加的消息（上一条 SQL + 错误说明）
    attempt: int  # 已修正的次数
    sql: str  # LLM 生成的 SQL（已还原占位符）
    guard_rejected: bool  # sql_guard 是否拒绝
    aggregate_rejected: bool  # 拒绝是否来自聚合校验（内部员工查明细）
    prepared: PreparedQuery  # 通过校验、改写、限行后的查询
    outcome: Literal["ok", "timeout", "error"]  # 执行结果
    error: str  # 执行出错的说明（给修正用，截 300 字）
    query: QueryResult  # 执行结果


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
# 辅助
# ---------------------------------------------------------------------------
async def customer_names(ctx: AgentContext) -> list[str]:
    """本轮消息和近几条上文里出现的客户姓名，送 LLM 前换成 <CUST_n>（架构 4.10）。"""
    if ctx.intent is not None and "names" in ctx.intent.data:
        return ctx.intent.data["names"]
    text = " ".join([ctx.message, *(m["content"] for m in history(ctx))])
    stmt = (
        select(SysUser.real_name)
        .where(SysUser.user_type == "CUSTOMER", func.locate(SysUser.real_name, text) > 0)
        .distinct()
        .limit(50)
    )
    return [n for n in (await ctx.db.scalars(stmt)).all() if n and len(n) >= 2]


async def _names_in_rows(ctx: AgentContext, result: QueryResult) -> set[str]:
    """送 LLM 的前 10 行里，取值等于某位客户姓名的文本单元格（不看列名，别名怎么起都认得出）。"""
    cells = {v for row in result.rows[:INTERPRET_ROWS] for v in row if isinstance(v, str) and 2 <= len(v) <= 64}
    if not cells:
        return set()
    stmt = select(SysUser.real_name).where(SysUser.user_type == "CUSTOMER", SysUser.real_name.in_(cells))
    return set((await ctx.db.scalars(stmt)).all())


async def _row_scope(ctx: AgentContext) -> RowScope:
    scope = await resolve_row_scope(ctx.principal, ctx.db)
    target = ctx.request.customer_id
    if target is None:
        return scope
    if requires_aggregate(scope.role):
        raise ForbiddenError(REJECT_MESSAGE)  # 内部员工不能指定单个客户；骨架的对象级授权已拒绝，这里再复核
    # 指定客户时只收窄、不放宽：骨架的授权节点已判过对象级，这里再复核一次
    if not scope.all_customers and target not in scope.customer_ids:
        raise ForbiddenError(REJECT_MESSAGE)
    return RowScope(role=scope.role, user_id=scope.user_id, all_customers=False, customer_ids=(target,))


def _trace_sql(sql: str) -> str | None:
    """只保留已知视图与列名，SQL 中的值和其他标识符不进入链路。"""
    known = set(VIEW_DDL)
    for ddl in VIEW_DDL.values():
        known.update(re.findall(r"^\s*([a-z_][a-z0-9_]*)\s+(?:INT|VARCHAR|CHAR|DECIMAL|DATE|DATETIME)\b",
                                ddl, flags=re.MULTILINE | re.IGNORECASE))
    try:
        tree = check_sql(sql, frozenset(VIEW_DDL))
        for node in list(tree.walk()):
            if isinstance(node, (exp.Literal, exp.BitString, exp.HexString, exp.ByteString, exp.Placeholder,
                                 exp.RawString, exp.UnicodeString, exp.Parameter, exp.SessionParameter, exp.Var)):
                node.replace(exp.Placeholder())
            elif isinstance(node, exp.Identifier) and node.name.lower() not in known:
                node.set("this", "redacted")
            elif isinstance(node, exp.Anonymous):
                node.set("this", "redacted_function")
        return tree.sql(dialect="mysql", comments=False)
    except Exception:  # noqa: BLE001 - 不可安全解析时不记录 SQL
        return None


def _record(ctx: AgentContext, tool: str, status: str, start: float, reason_code: str | None = None) -> None:
    elapsed = int((time.perf_counter() - start) * 1000)
    ctx.tool_calls.append({"tool": tool, "status": status, "execution_time_ms": elapsed})
    with trace_span("SQL 判定" if tool == "sql_guard" else "数据分析", "guard" if tool == "sql_guard" else "sql",
                    {"step": tool, "result": status, "execution_time_ms": elapsed, "reason_code": reason_code}):
        pass


def _extras(sql: str | None, query_result: dict[str, Any] | None) -> dict[str, Any]:
    return {"sql": sql, "query_result": query_result}


def _masked_result(result: QueryResult) -> dict[str, Any]:
    """展示给员工的结果：文本单元格里的证件号、手机号、银行卡号掩码（OQ-16 员工视图）。"""
    data = result.to_api()
    data["rows"] = [[mask_text(v) if isinstance(v, str) else v for v in row] for row in result.rows]
    return data


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= _MAX_CELL_CHARS else text[:_MAX_CELL_CHARS] + "…"


def format_for_llm(result: QueryResult) -> str:
    """前 10 行 + 总行数（FR-304）。"""
    lines = [" | ".join(result.columns)]
    lines += [" | ".join(_cell(v) for v in row) for row in result.rows[:INTERPRET_ROWS]]
    total = f"共 {result.total_rows} 行"
    if result.truncated:
        total += "（结果超过 100 行，已截断，只返回前 100 行）"
    if len(result.rows) > INTERPRET_ROWS:
        total += f"，以上只列出前 {INTERPRET_ROWS} 行"
    return "\n".join(lines) + "\n" + total


def _suggestions(state: AnalystState) -> list[str]:
    table = AGGREGATE_SUGGESTIONS if requires_aggregate(state["scope"].role) else SUGGESTIONS
    return table.get(state["intent"].name, [])


# ---------------------------------------------------------------------------
# 节点
# ---------------------------------------------------------------------------
def route_intent(state: AnalystState) -> str:
    """6 类查询意图各走一条边进 select_schema；其他意图（含不该到这里的"写操作"）进 reject。"""
    message = state.get("message", "")
    if (re.search(r"收益率|回报率|投资收益", message)
            and not re.search(r"预期|预计|目标|产品.*年化", message)
            and re.search(r"上个?季度|上季度|上季|去年|上月|上个?月|过去|历史|此前|以前|期间", message)):
        return "historical_return_unavailable"
    name = state["intent"].name
    return name if name in INTENT_VIEWS else "reject"


async def historical_return_unavailable(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """持仓视图只有当前快照，无法从最近交易时间推算历史区间收益。"""
    return {"result": HandlerResult(
        text="当前数据只有持仓快照，缺少所查询期间的期初、期末及资金流数据，无法可靠计算该期间收益率。",
        extras=_extras(None, None),
    )}


async def reject(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    raise ForbiddenError(REJECT_MESSAGE)  # 写操作在授权一步已被拒绝；其余意图失败即关闭


async def select_schema(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    intent = state["intent"].name
    scope = await _row_scope(ctx)
    allowed = views_for_role(scope.role)
    if INTENT_VIEWS[intent][0] not in allowed:
        # 意图的主视图不在本角色白名单里（内部员工问工单）：失败即关闭，不调 LLM
        raise ForbiddenError(REJECT_MESSAGE)
    views = [v for v in INTENT_VIEWS[intent] if v in allowed]
    aggregate_only = requires_aggregate(scope.role)
    shots = list(aggregate_few_shots(intent, scope.role)) if aggregate_only else prompts.FEW_SHOTS.get(intent, [])
    logger.info(
        "NL2SQL 意图=%s 注入视图=%s few-shot=%d trace_id=%s",
        intent,
        ",".join(views),
        len(shots),
        ctx.request.trace_id,
    )
    schema_inputs = {
        "ddl": "\n\n".join(VIEW_DDL[v] for v in views),
        "examples": prompts.format_examples(intent, shots),
        "role_rules": prompts.ANALYST_RULES if aggregate_only else "",
    }
    return {"scope": scope, "schema_inputs": schema_inputs, "repair_messages": [], "attempt": 0}


async def generate_sql(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    inputs = {
        **state["schema_inputs"],
        "history": history(ctx),
        "question": ctx.message,
        "repair": state.get("repair_messages") or [],
    }
    start = time.perf_counter()
    try:
        data = await invoke_json(ctx, prompts.GENERATE_PROMPT, inputs, await customer_names(ctx))
    except ValueError:
        _record(ctx, "nl2sql", "error", start)
        return {"sql": ""}
    _record(ctx, "nl2sql", "success", start)
    sql = data.get("sql")
    if isinstance(sql, str):
        with trace_span("生成 SQL", "sql", {"sql": _trace_sql(sql)}):
            pass
    return {"sql": sql.strip() if isinstance(sql, str) else ""}


def route_after_generate(state: AnalystState) -> Literal["guard", "no_sql"]:
    return "guard" if state.get("sql") else "no_sql"


async def no_sql(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    if state.get("attempt", 0) == 0:
        # 内部员工的提示词要求"查明细时 sql 返回空"，所以没给 SQL 时说明只能问汇总
        text = prompts.ANALYST_NO_SQL_TEXT if requires_aggregate(state["scope"].role) else prompts.NO_SQL_TEXT
        return {"result": HandlerResult(text=text, suggestions=_suggestions(state), extras=_extras(None, None))}
    # 修正时没给出 SQL：按执行失败回复，sql 字段是上一次实际执行的那条
    return {"result": HandlerResult(text=prompts.EXEC_ERROR_TEXT, extras=_extras(state["prepared"].final_sql, None))}


async def guard(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """sql_guard → 行范围改写 → 限行 → 复检，全部在 pipeline.prepare_sql 里。"""
    ctx = runtime.context.ctx
    start = time.perf_counter()
    try:
        prepared = prepare_sql(state["sql"], state["scope"])
    except SqlRejectedError as exc:
        _record(ctx, "sql_guard", "error", start, reason_code=type(exc).__name__)
        audit(
            "nl2sql.rejected",
            user_id=ctx.principal.user_id,
            role=str(ctx.principal.role),
            reason=exc.reason,
            trace_id=ctx.request.trace_id,
        )
        return {"guard_rejected": True, "aggregate_rejected": isinstance(exc, AggregateRejectedError)}
    _record(ctx, "sql_guard", "success", start)
    return {"guard_rejected": False, "aggregate_rejected": False, "prepared": prepared}


def route_after_guard(state: AnalystState) -> Literal["rejected", "execute"]:
    return "rejected" if state.get("guard_rejected") else "execute"


async def rejected(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    # 内部员工查明细被聚合校验拒绝时说明原因；其余拒绝（白名单、危险语句）一律只回"不允许执行该操作"
    text = prompts.ANALYST_REJECT_TEXT if state.get("aggregate_rejected") else REJECT_MESSAGE
    return {"result": HandlerResult(text=text, extras={**_extras(state["sql"], None), "rejected": True})}


async def execute(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """缓存或 nl2sql_ro 只读执行，全部在 pipeline.execute_prepared 里。"""
    ctx = runtime.context.ctx
    start = time.perf_counter()
    try:
        with trace_span("执行 SQL", "sql") as attrs:
            result = await execute_prepared(state["prepared"], state["scope"])
            attrs["row_count"] = result.total_rows
    except QueryTimeoutError:
        _record(ctx, "sql_executor", "timeout", start)
        return {"outcome": "timeout"}
    except QueryExecutionError as exc:
        _record(ctx, "sql_executor", "error", start)
        logger.info("NL2SQL 执行出错（第 %d 次）: %s", state.get("attempt", 0) + 1, exc)
        return {"outcome": "error", "error": str(exc)[:300]}
    _record(ctx, "sql_executor", "success", start)
    return {"outcome": "ok", "query": result}


def route_after_execute(state: AnalystState) -> Literal["timeout", "repair", "exec_error", "empty", "interpret"]:
    outcome = state["outcome"]
    if outcome == "timeout":
        return "timeout"
    if outcome == "error":
        return "repair" if state.get("attempt", 0) < MAX_REPAIRS else "exec_error"
    return "interpret" if state["query"].rows else "empty"


async def repair(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    sql = state["sql"]
    messages = [
        *(state.get("repair_messages") or []),
        {"role": "assistant", "content": f'{{"sql": "{sql}"}}'},
        {"role": "user", "content": prompts.REPAIR_USER.format(error=state.get("error", ""), sql=sql)},
    ]
    return {"repair_messages": messages, "attempt": state.get("attempt", 0) + 1}


async def timeout(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    seconds = get_settings().NL2SQL_MAX_EXECUTION_MS / 1000
    return {
        "result": HandlerResult(
            text=prompts.TIMEOUT_TEXT.format(seconds=seconds), extras=_extras(state["prepared"].final_sql, None)
        )
    }


async def exec_error(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    return {"result": HandlerResult(text=prompts.EXEC_ERROR_TEXT, extras=_extras(state["prepared"].final_sql, None))}


def _result_extras(state: AnalystState) -> dict[str, Any]:
    result = state["query"]
    return {**_extras(state["prepared"].final_sql, _masked_result(result)), "cached": result.cached}


async def empty(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    return {
        "result": HandlerResult(
            text=prompts.EMPTY_RESULT_TEXT, suggestions=_suggestions(state), extras=_result_extras(state)
        )
    }


async def interpret(state: AnalystState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """结果解读：INTERPRET_PROMPT | chat_model()，只给前 10 行和总行数，客户姓名先换占位符。"""
    ctx = runtime.context.ctx
    result = state["query"]
    if re.search(r"收益率|回报率", ctx.message):
        # 数值由 SQL 返回，不能让模型再次把百分比原值乘以 100。
        lines = ["、".join(result.columns)]
        lines.extend("、".join(_cell(v) for v in row) for row in result.rows[:INTERPRET_ROWS])
        return {"result": HandlerResult(
            text="查询结果原值如下，请结合查询字段和 SQL 确认单位：\n\n" + "\n".join(lines),
            suggestions=_suggestions(state), extras=_result_extras(state),
        )}
    names = sorted({*await customer_names(ctx), *await _names_in_rows(ctx, result)})
    chain = prompts.INTERPRET_PROMPT | ctx.llm.chat_model(masker=ctx.masker, customer_names=names)
    inputs = {"result": format_for_llm(result), "question": ctx.message}
    common = {"suggestions": _suggestions(state), "extras": _result_extras(state)}
    if ctx.stream:
        return {"result": HandlerResult(stream=_stream_text(ctx, chain, inputs), **common)}
    msg = await chain.ainvoke(inputs)
    _note_backup(ctx, msg)
    return {"result": HandlerResult(text=_text(msg).strip(), **common)}


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------
def build_analyst_graph() -> StateGraph:
    """未编译的子图，由骨架编译并挂到 handle 节点。"""
    g = StateGraph(AnalystState, context_schema=AgentRun)
    nodes = {
        "reject": reject,
        "historical_return_unavailable": historical_return_unavailable,
        "select_schema": select_schema,
        "generate_sql": generate_sql,
        "no_sql": no_sql,
        "guard": guard,
        "rejected": rejected,
        "execute": execute,
        "repair": repair,
        "timeout": timeout,
        "exec_error": exec_error,
        "empty": empty,
        "interpret": interpret,
    }
    for name, fn in nodes.items():
        g.add_node(name, fn)

    g.add_conditional_edges(START, route_intent, {
        **{i: "select_schema" for i in INTENT_VIEWS}, "reject": "reject",
        "historical_return_unavailable": "historical_return_unavailable",
    })
    g.add_edge("select_schema", "generate_sql")
    g.add_conditional_edges("generate_sql", route_after_generate, {"guard": "guard", "no_sql": "no_sql"})
    g.add_conditional_edges("guard", route_after_guard, {"rejected": "rejected", "execute": "execute"})
    g.add_conditional_edges(
        "execute",
        route_after_execute,
        {
            "timeout": "timeout",
            "repair": "repair",
            "exec_error": "exec_error",
            "empty": "empty",
            "interpret": "interpret",
        },
    )
    g.add_edge("repair", "generate_sql")
    for terminal in (
        "reject", "historical_return_unavailable", "no_sql", "rejected", "timeout", "exec_error", "empty", "interpret"
    ):
        g.add_edge(terminal, END)
    return g
