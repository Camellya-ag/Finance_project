"""数据分析 Agent（FR-301 至 FR-306，架构 3.2、4.3）。

意图 6 类：持仓、收益、交易、客户统计、产品统计、工单；另有内部意图"写操作"（一律拒绝，不生成 SQL）。

每轮流程：
1. 意图分类（LLM，JSON）；置信度低于 0.6 由骨架追问。
2. 授权：入口权限 chat.analyst（客户没有，403）；请求里带 customer_id 时再做对象级判定。
3. 按意图只注入相关视图的说明（≤3 张）和 4 条 few-shot，LLM 生成 SQL。问题里的客户姓名换成 <CUST_n> 占位符，
   生成的 SQL 由 LLM 客户端还原后再交给 sql_guard，所以还原进 SQL 的值同样受校验约束。
4. sql_guard → 行范围改写 → 限行 → 复检 → 缓存或 nl2sql_ro 只读执行（app/ai/nl2sql/pipeline.py）。
   执行报错（列名写错等）把错误说明交给 LLM 修正一次；被 guard 拒绝的不修正，直接返回"不允许执行该操作"。
5. 结果解读：只把前 10 行和总行数给 LLM（FR-304），送出前客户姓名换成占位符，证件、手机、银行卡同样替换。

返回体在公共字段之外带 sql（实际执行的 SQL）和 query_result {columns, rows, total_rows, truncated}。
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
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
from app.ai.nl2sql.catalog import INTENT_VIEWS, INTENTS, VIEW_DDL, views_for_role
from app.ai.nl2sql.executor import QueryExecutionError, QueryResult, QueryTimeoutError
from app.ai.nl2sql.guard import REJECT_MESSAGE, SqlRejectedError
from app.ai.nl2sql.pipeline import PreparedQuery, execute_prepared, prepare_sql
from app.ai.nl2sql.scope import RowScope, resolve_row_scope
from app.ai.prompts import analyst as prompts
from app.core.config import get_settings
from app.core.exceptions import ForbiddenError
from app.core.mask import mask_text
from app.core.security.audit import audit
from app.core.security.policy import CustomerResource
from app.model.entities import SysUser

logger = logging.getLogger("app.agent.analyst")

FALLBACK_TEXT = "抱歉，数据分析服务暂时不可用，请稍后重试。"
WRITE_INTENT = "写操作"
OTHER_INTENT = "其他"
ALL_LABELS = (*INTENTS, WRITE_INTENT, OTHER_INTENT)
INTERPRET_ROWS = 10  # 解读只给 LLM 前 10 行（FR-304）
_MAX_CELL_CHARS = 60

_PERMISSION_BY_INTENT = {intent: "chat.analyst" for intent in INTENTS}
_PERMISSION_BY_INTENT[WRITE_INTENT] = "nl2sql.write"  # 没有任何角色持有：写操作请求必被拒绝并审计

_SUGGESTIONS = {
    "持仓": ["持仓市值最高的 5 位客户", "各类型产品的持仓市值分布"],
    "收益": ["哪些持仓目前是亏损的？", "各产品类型的平均收益率"],
    "交易": ["最近 30 天的申购总金额", "各交易类型的笔数和金额"],
    "客户统计": ["各风险等级的客户有多少？", "风评已经过期的客户"],
    "产品统计": ["各类型产品各有多少只？", "预期收益率最高的 5 只在售产品"],
    "工单": ["各状态的工单有多少？", "还没完成的紧急工单"],
}


@register_agent
class AnalystAgent(AgentBase):
    name: ClassVar[str] = "analyst"
    label: ClassVar[str] = "数据分析"
    entry_permission: ClassVar[str] = "chat.analyst"
    capabilities: ClassVar[frozenset[str]] = frozenset({"chat.analyst"})
    fallback_text: ClassVar[str] = FALLBACK_TEXT

    # -- 钩子 -------------------------------------------------------------------
    def _scenario_name(self) -> str:
        return "data_analysis"

    def required_permission(self, intent: str) -> str:
        return _PERMISSION_BY_INTENT.get(intent, "chat.unknown")  # 不认识的意图：失败即关闭

    def build_resource(self, ctx: AgentContext, intent: IntentResult) -> CustomerResource | None:
        # 指定了客户就要过对象级授权：顾问、经理只能指定名下客户
        target = ctx.request.customer_id
        return CustomerResource(target) if target is not None else None

    def get_handler(self, intent: str) -> Handler:
        if intent in INTENT_VIEWS:
            return self._handle_query
        raise ForbiddenError(REJECT_MESSAGE)  # 写操作在授权一步已被拒绝；其余意图失败即关闭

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
            logger.warning("数据分析意图分类输出无法解析为 JSON")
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
        """本轮消息和近几条上文里出现的客户姓名，送 LLM 前换成 <CUST_n>（架构 4.10）。"""
        if ctx.intent is not None and "names" in ctx.intent.data:
            return ctx.intent.data["names"]
        text = " ".join([ctx.message, *(m["content"] for m in history_as_messages(ctx.history, 4))])
        stmt = (
            select(SysUser.real_name)
            .where(SysUser.user_type == "CUSTOMER", func.locate(SysUser.real_name, text) > 0)
            .distinct()
            .limit(50)
        )
        return [n for n in (await ctx.db.scalars(stmt)).all() if n and len(n) >= 2]

    async def _names_in_rows(self, ctx: AgentContext, result: QueryResult) -> set[str]:
        """送 LLM 的前 10 行里，取值等于某位客户姓名的文本单元格（不看列名，别名怎么起都认得出）。"""
        cells = {v for row in result.rows[:INTERPRET_ROWS] for v in row if isinstance(v, str) and 2 <= len(v) <= 64}
        if not cells:
            return set()
        stmt = select(SysUser.real_name).where(SysUser.user_type == "CUSTOMER", SysUser.real_name.in_(cells))
        return set((await ctx.db.scalars(stmt)).all())

    # -- 查询 --------------------------------------------------------------------
    async def _row_scope(self, ctx: AgentContext) -> RowScope:
        scope = await resolve_row_scope(ctx.principal, ctx.db)
        target = ctx.request.customer_id
        if target is None:
            return scope
        # 指定客户时只收窄、不放宽：授权钩子已判过对象级，这里再复核一次
        if not scope.all_customers and target not in scope.customer_ids:
            raise ForbiddenError(REJECT_MESSAGE)
        return RowScope(role=scope.role, user_id=scope.user_id, all_customers=False, customer_ids=(target,))

    def _record(self, ctx: AgentContext, tool: str, status: str, start: float) -> None:
        ctx.tool_calls.append(
            {"tool": tool, "status": status, "execution_time_ms": int((time.perf_counter() - start) * 1000)}
        )

    async def _generate_sql(self, ctx: AgentContext, messages: list[dict[str, Any]]) -> str:
        start = time.perf_counter()
        try:
            data, res = await ctx.llm.chat_json(
                messages, masker=ctx.masker, customer_names=await self._customer_names(ctx)
            )
        except ValueError:
            self._record(ctx, "nl2sql", "error", start)
            return ""
        if res.used_backup:
            ctx.add_degraded("llm_backup")
        self._record(ctx, "nl2sql", "success", start)
        sql = data.get("sql")
        return sql.strip() if isinstance(sql, str) else ""

    def _prepare(self, ctx: AgentContext, sql: str, scope: RowScope) -> PreparedQuery:
        start = time.perf_counter()
        try:
            prepared = prepare_sql(sql, scope)
        except SqlRejectedError as exc:
            self._record(ctx, "sql_guard", "error", start)
            audit(
                "nl2sql.rejected",
                user_id=ctx.principal.user_id,
                role=str(ctx.principal.role),
                reason=exc.reason,
                trace_id=ctx.request.trace_id,
            )
            raise
        self._record(ctx, "sql_guard", "success", start)
        return prepared

    async def _execute(self, ctx: AgentContext, prepared: PreparedQuery, scope: RowScope) -> QueryResult:
        start = time.perf_counter()
        try:
            result = await execute_prepared(prepared, scope)
        except QueryTimeoutError:
            self._record(ctx, "sql_executor", "timeout", start)
            raise
        except QueryExecutionError:
            self._record(ctx, "sql_executor", "error", start)
            raise
        self._record(ctx, "sql_executor", "success", start)
        return result

    async def _handle_query(self, ctx: AgentContext) -> HandlerResult:
        assert ctx.intent is not None  # noqa: S101
        intent = ctx.intent.name
        scope = await self._row_scope(ctx)
        views = [v for v in INTENT_VIEWS[intent] if v in views_for_role(scope.role)]
        system = prompts.GENERATE_SYSTEM.format(
            ddl="\n\n".join(VIEW_DDL[v] for v in views), examples=prompts.format_examples(intent)
        )
        logger.info(
            "NL2SQL 意图=%s 注入视图=%s few-shot=%d trace_id=%s",
            intent,
            ",".join(views),
            len(prompts.FEW_SHOTS.get(intent, [])),
            ctx.request.trace_id,
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            *history_as_messages(ctx.history, 4),
            {"role": "user", "content": ctx.message},
        ]
        suggestions = _SUGGESTIONS.get(intent, [])
        sql = await self._generate_sql(ctx, messages)
        if not sql:
            return HandlerResult(text=prompts.NO_SQL_TEXT, suggestions=suggestions, extras=_extras(None, None))

        result: QueryResult | None = None
        prepared: PreparedQuery | None = None
        for attempt in range(2):  # 执行出错时让 LLM 修正一次
            try:
                prepared = self._prepare(ctx, sql, scope)
            except SqlRejectedError:
                return HandlerResult(text=REJECT_MESSAGE, extras={**_extras(sql, None), "rejected": True})
            try:
                result = await self._execute(ctx, prepared, scope)
                break
            except QueryTimeoutError:
                seconds = get_settings().NL2SQL_MAX_EXECUTION_MS / 1000
                return HandlerResult(
                    text=prompts.TIMEOUT_TEXT.format(seconds=seconds), extras=_extras(prepared.final_sql, None)
                )
            except QueryExecutionError as exc:
                logger.info("NL2SQL 执行出错（第 %d 次）: %s", attempt + 1, exc)
                if attempt == 1:
                    return HandlerResult(text=prompts.EXEC_ERROR_TEXT, extras=_extras(prepared.final_sql, None))
                messages = [
                    *messages,
                    {"role": "assistant", "content": f'{{"sql": "{sql}"}}'},
                    {"role": "user", "content": prompts.REPAIR_USER.format(error=str(exc)[:300], sql=sql)},
                ]
                sql = await self._generate_sql(ctx, messages)
                if not sql:
                    return HandlerResult(text=prompts.EXEC_ERROR_TEXT, extras=_extras(prepared.final_sql, None))
        assert result is not None and prepared is not None  # noqa: S101

        extras = {**_extras(prepared.final_sql, _masked_result(result)), "cached": result.cached}
        if not result.rows:
            return HandlerResult(text=prompts.EMPTY_RESULT_TEXT, suggestions=suggestions, extras=extras)

        names = sorted({*await self._customer_names(ctx), *await self._names_in_rows(ctx, result)})
        interp = [
            {"role": "system", "content": prompts.INTERPRET_SYSTEM.format(result=_format_for_llm(result))},
            {"role": "user", "content": ctx.message},
        ]
        if ctx.stream:
            stream = ctx.llm.stream_chat(interp, masker=ctx.masker, customer_names=names)
            return HandlerResult(stream=_track_backup(ctx, stream), suggestions=suggestions, extras=extras)
        res = await ctx.llm.chat(interp, masker=ctx.masker, customer_names=names)
        if res.used_backup:
            ctx.add_degraded("llm_backup")
        return HandlerResult(text=res.content.strip(), suggestions=suggestions, extras=extras)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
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


def _format_for_llm(result: QueryResult) -> str:
    """前 10 行 + 总行数（FR-304）。"""
    lines = [" | ".join(result.columns)]
    lines += [" | ".join(_cell(v) for v in row) for row in result.rows[:INTERPRET_ROWS]]
    total = f"共 {result.total_rows} 行"
    if result.truncated:
        total += "（结果超过 100 行，已截断，只返回前 100 行）"
    if len(result.rows) > INTERPRET_ROWS:
        total += f"，以上只列出前 {INTERPRET_ROWS} 行"
    return "\n".join(lines) + "\n" + total


async def _track_backup(ctx: AgentContext, stream: LLMStream) -> AsyncIterator[str]:
    async for piece in stream:
        yield piece
    if stream.used_backup:
        ctx.add_degraded("llm_backup")
