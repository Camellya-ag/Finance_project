"""NL2SQL 的执行流水线：guard →（内部员工）聚合校验 → 行范围改写 → 限行 → 复检 → 缓存 / 只读执行（架构 4.3）。

    prepared = prepare_sql(llm_sql, scope)      # 不通过抛 SqlRejectedError
    result = await execute_prepared(prepared, scope)

复检：最终 SQL 是从改写后的 AST 生成的字符串，再把这个字符串重新解析一遍，要求
1. 重新过 check_sql（同一份白名单）；2. 每个带客户维度的视图都包在本次的过滤子查询里；
3. 最外层有 LIMIT 且不超过 101；4. 重新生成的 SQL 与要执行的字符串完全一致；
5. 只能查汇总的角色（内部员工），再过一遍聚合校验，并确认人数门槛 HAVING COUNT(*) >= 3 仍在（aggregate_guard）。
第 4 条保证"校验的 AST"和"送给 MySQL 的字符串"是同一个东西，执行的是复检过的那一份。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine

from app.ai.nl2sql import cache
from app.ai.nl2sql.aggregate_guard import enforce_aggregate, verify_aggregate
from app.ai.nl2sql.catalog import requires_aggregate, views_for_role
from app.ai.nl2sql.executor import QueryResult, connect_ro, enforce_row_limit, run_select, verify_row_limit
from app.ai.nl2sql.guard import SqlRejectedError, check_sql, referenced_views, to_sql
from app.ai.nl2sql.scope import RowScope, apply_row_scope, verify_row_scope


@dataclass(frozen=True)
class PreparedQuery:
    original_sql: str  # LLM 生成的原文（已还原占位符）
    final_sql: str  # 实际执行的 SQL
    views: frozenset[str]


def prepare_sql(sql: str, scope: RowScope) -> PreparedQuery:
    allowed = views_for_role(scope.role)
    aggregate_only = requires_aggregate(scope.role)
    tree = check_sql(sql, allowed)
    if aggregate_only:
        tree = enforce_aggregate(tree)
    limited = enforce_row_limit(apply_row_scope(tree, scope))
    final_sql = to_sql(limited)

    # 复检：执行的字符串必须能重新通过全部检查，且生成结果不变
    again = check_sql(final_sql, allowed)
    verify_row_scope(again, scope)
    if aggregate_only:
        verify_aggregate(again)
    verify_row_limit(again)
    if to_sql(again) != final_sql:
        raise SqlRejectedError("改写后的 SQL 重新解析结果不一致")
    return PreparedQuery(original_sql=sql, final_sql=final_sql, views=referenced_views(again))


async def execute_prepared(
    prepared: PreparedQuery, scope: RowScope, *, engine: AsyncEngine | None = None, use_cache: bool = True
) -> QueryResult:
    async with connect_ro(engine) as conn:
        snapshot = await cache.data_snapshot(conn, prepared.views)
        key = cache.cache_key(prepared.final_sql, scope, snapshot)
        if use_cache:
            hit = await cache.get_cached(key)
            if hit is not None:
                return hit
        result = await run_select(conn, prepared.final_sql)
    result.data_snapshot = snapshot
    if use_cache:
        await cache.set_cached(key, result)
    return result
