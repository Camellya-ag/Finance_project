"""查询结果缓存（FR-305）：Redis，10 分钟。

缓存键 nl2sql:result:{sha256}，摘要的输入是三部分：
1. 查询定义：最终执行的 SQL。由 sqlglot 从 AST 生成，大小写、空白、注释都已规范化，并且已经带上行范围过滤；
2. 用户权限范围：角色、用户 id、可见客户编号（RowScope.cache_part）。不同角色、不同用户一定是不同的键；
3. 数据时点：查询涉及的视图的行数和最大时间戳（data_snapshot），数据变了键就变。

数据时点只看行数、时间戳和金额合计，只改状态、不动这些列的更新在 10 分钟内可能读到旧结果，见报告遗留问题。
Redis 不可用时不缓存，照常查库，不让缓存故障变成查询故障。
"""

from __future__ import annotations

import hashlib
import json
import logging

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.ai.nl2sql.executor import QueryResult, to_jsonable
from app.ai.nl2sql.scope import RowScope
from app.core.database import get_redis

logger = logging.getLogger("app.nl2sql.cache")

CACHE_TTL_SECONDS = 600
CACHE_PREFIX = "nl2sql:result:"

# 视图 → 判断"数据变没变"的聚合（固定写死，不含任何外部输入）
_SNAPSHOT_EXPR: dict[str, str] = {
    "v_customer": "SELECT CONCAT_WS('|', COUNT(*), MAX(assessment_valid_until), SUM(total_assets)) FROM v_customer",
    "v_employee": "SELECT CONCAT_WS('|', COUNT(*), SUM(account_status = '正常')) FROM v_employee",
    "v_product": "SELECT CONCAT_WS('|', COUNT(*), MAX(nav_date), SUM(nav), SUM(status = '在售')) FROM v_product",
    "v_transaction": "SELECT CONCAT_WS('|', COUNT(*), MAX(trade_time), MAX(confirm_date)) FROM v_transaction",
    "v_holdings": "SELECT CONCAT_WS('|', COUNT(*), MAX(last_trade_time), SUM(current_value)) FROM v_holdings",
    "v_risk_assessment": "SELECT CONCAT_WS('|', COUNT(*), MAX(assessment_date)) FROM v_risk_assessment",
    "v_risk_alert": "SELECT CONCAT_WS('|', COUNT(*), MAX(create_time), MAX(handle_time)) FROM v_risk_alert",
    "v_work_order": "SELECT CONCAT_WS('|', COUNT(*), MAX(update_time)) FROM v_work_order",
}


async def data_snapshot(conn: AsyncConnection, views: frozenset[str]) -> str:
    """当天日期（v_customer.age 按 CURDATE 算）加每个涉及视图的聚合，拼成一个字符串。"""
    parts = ["CURDATE()"] + [f"({_SNAPSHOT_EXPR[v]})" for v in sorted(views) if v in _SNAPSHOT_EXPR]
    row = (await conn.exec_driver_sql("SELECT " + ", ".join(parts), execution_options={"no_parameters": True})).one()
    return json.dumps([to_jsonable(v) for v in row], ensure_ascii=False)


def cache_key(final_sql: str, scope: RowScope, snapshot: str) -> str:
    material = json.dumps(
        {
            "sql": final_sql,
            "scope": scope.cache_part(),
            "role": str(scope.role),
            "user_id": scope.user_id,
            "snapshot": snapshot,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return CACHE_PREFIX + hashlib.sha256(material.encode("utf-8")).hexdigest()


async def get_cached(key: str) -> QueryResult | None:
    try:
        raw = await get_redis().get(key)
    except (RedisError, OSError) as exc:
        logger.warning("NL2SQL 缓存读取失败: %s", type(exc).__name__)
        return None
    if raw is None:
        return None
    try:
        return QueryResult.from_cache(json.loads(raw))
    except (ValueError, KeyError, TypeError):
        logger.warning("NL2SQL 缓存内容无法解析，忽略")
        return None


async def set_cached(key: str, result: QueryResult) -> None:
    try:
        await get_redis().set(key, json.dumps(result.to_cache(), ensure_ascii=False), ex=CACHE_TTL_SECONDS)
    except (RedisError, OSError) as exc:
        logger.warning("NL2SQL 缓存写入失败: %s", type(exc).__name__)
