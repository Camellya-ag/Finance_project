"""限行与只读执行（FR-303，架构 4.3）。

限行：在 AST 上把最外层的 LIMIT 合并成 min(原 LIMIT, 101)，没有就加 LIMIT 101；OFFSET 原样保留。
多取 1 行用来判断是否超过 100 行：超过时只返回前 100 行并标 truncated。SQL 自带 LIMIT 20 时仍返回 20 行。
不用 `SELECT * FROM (...) t LIMIT 101` 外包：MySQL 派生表里有重名列（两张视图的 customer_id）会报 1060，
外包后内层 ORDER BY 也可能失效。改 AST 上的 LIMIT 节点同样不拼接字符串，不会和原 LIMIT 冲突。

执行：只用 nl2sql_ro 账号的只读引擎（get_ro_engine）。超时两层：
- 数据库侧：只读引擎每个连接建立时 SET SESSION max_execution_time = NL2SQL_MAX_EXECUTION_MS，超时由 MySQL 中止（3024）；
- 驱动侧：asyncio.timeout 兜底（多给 2 秒），防止网络卡住时一直等。
用 exec_driver_sql 原样执行，不经 SQLAlchemy 的 text()：text() 会把字符串里的 ':xx' 当成绑定参数；
同时带 no_parameters，驱动不会把 '%' 当格式符。
"""

from __future__ import annotations

import asyncio
import base64
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlglot import exp

from app.ai.nl2sql.guard import SqlRejectedError
from app.core.config import get_settings

MAX_ROWS = 100
FETCH_ROWS = MAX_ROWS + 1
_DRIVER_TIMEOUT_MARGIN_SECONDS = 2.0
_MYSQL_QUERY_INTERRUPTED = 3024  # ER_QUERY_TIMEOUT：超过 max_execution_time


class QueryTimeoutError(TimeoutError):
    """查询超过 NL2SQL_MAX_EXECUTION_MS 被中止。"""


class QueryExecutionError(Exception):
    """数据库执行出错（列名写错等）。message 是 MySQL 的错误说明，不含连接信息。"""


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    total_rows: int  # 返回的行数（≤ 100）；truncated 为 true 时实际结果更多
    truncated: bool
    cached: bool = False
    execution_time_ms: int = 0
    data_snapshot: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_api(self) -> dict[str, Any]:
        """API 返回结构 query_result {columns, rows, total_rows, truncated}（API 2.2）。"""
        return {
            "columns": self.columns,
            "rows": self.rows,
            "total_rows": self.total_rows,
            "truncated": self.truncated,
        }

    def to_cache(self) -> dict[str, Any]:
        return {**self.to_api(), "data_snapshot": self.data_snapshot}

    @classmethod
    def from_cache(cls, data: dict[str, Any]) -> QueryResult:
        return cls(
            columns=list(data["columns"]),
            rows=[list(r) for r in data["rows"]],
            total_rows=int(data["total_rows"]),
            truncated=bool(data["truncated"]),
            cached=True,
            data_snapshot=str(data.get("data_snapshot", "")),
        )


# ---------------------------------------------------------------------------
# 限行
# ---------------------------------------------------------------------------
def _literal_int(node: exp.Expression | None) -> int | None:
    if node is None:
        return None
    if isinstance(node, exp.Literal) and not node.is_string and str(node.this).isdigit():
        return int(str(node.this))
    raise SqlRejectedError("LIMIT 只能是非负整数")


def _limit_value(tree: exp.Query) -> int | None:
    limit = tree.args.get("limit")
    if limit is None:
        return None
    if not isinstance(limit, exp.Limit):
        raise SqlRejectedError("不支持的 LIMIT 写法")
    return _literal_int(limit.expression)


def enforce_row_limit(tree: exp.Query, fetch_rows: int = FETCH_ROWS) -> exp.Query:
    """返回新 AST：最外层 LIMIT = min(原 LIMIT, fetch_rows)。"""
    if not isinstance(tree, exp.Select | exp.Union):
        raise SqlRejectedError("只允许 SELECT")
    tree = tree.copy()
    current = _limit_value(tree)
    _literal_int(getattr(tree.args.get("offset"), "expression", None))  # OFFSET 也必须是整数字面量
    target = fetch_rows if current is None else min(current, fetch_rows)
    tree.set("limit", exp.Limit(expression=exp.Literal.number(target)))
    return tree


def verify_row_limit(tree: exp.Query, fetch_rows: int = FETCH_ROWS) -> None:
    current = _limit_value(tree)
    if current is None or current > fetch_rows:
        raise SqlRejectedError("最终 SQL 缺少行数限制")


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------
def to_jsonable(value: Any) -> Any:
    """结果单元格转成 JSON 可序列化的值，缓存命中和未命中返回的类型一致。"""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Decimal):
        # 整数（COUNT、整数列的 SUM）给 int；带小数的（金额、份额、占比）按字符串原样给，保留末尾的 0，
        # 不经浮点（金额按字符串显示的口径，前端画图时再转数字）
        if value.as_tuple().exponent >= 0:
            return int(value)
        return str(value)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, bytes | bytearray):
        try:
            return bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return base64.b64encode(bytes(value)).decode("ascii")
    return str(value)


def _mysql_errno(exc: DBAPIError) -> int | None:
    args = getattr(exc.orig, "args", ()) or ()
    return args[0] if args and isinstance(args[0], int) else None


def _mysql_message(exc: DBAPIError) -> str:
    args = getattr(exc.orig, "args", ()) or ()
    return str(args[1]) if len(args) > 1 else type(exc.orig).__name__


async def run_select(
    conn: AsyncConnection, sql: str, *, max_rows: int = MAX_ROWS, timeout_ms: int | None = None
) -> QueryResult:
    """在给定的只读连接上执行已校验、已限行的 SQL。"""
    ms = timeout_ms if timeout_ms is not None else get_settings().NL2SQL_MAX_EXECUTION_MS
    start = time.perf_counter()
    try:
        async with asyncio.timeout(ms / 1000 + _DRIVER_TIMEOUT_MARGIN_SECONDS):
            # no_parameters：驱动不做 % 格式化，LIKE '%债券%' 原样送给 MySQL
            result = await conn.exec_driver_sql(sql, execution_options={"no_parameters": True})
            columns = list(result.keys())
            raw = result.fetchmany(max_rows + 1)
    except TimeoutError:
        raise QueryTimeoutError("查询超时") from None
    except DBAPIError as exc:
        if _mysql_errno(exc) == _MYSQL_QUERY_INTERRUPTED:
            raise QueryTimeoutError("查询超时") from None
        raise QueryExecutionError(_mysql_message(exc)) from None
    truncated = len(raw) > max_rows
    rows = [[to_jsonable(v) for v in row] for row in raw[:max_rows]]
    return QueryResult(
        columns=columns,
        rows=rows,
        total_rows=len(rows),
        truncated=truncated,
        execution_time_ms=int((time.perf_counter() - start) * 1000),
    )


def connect_ro(engine: AsyncEngine | None = None):
    """只读连接。不传 engine 时用 nl2sql_ro 的只读引擎。"""
    from app.core.database import get_ro_engine

    return (engine or get_ro_engine()).connect()
