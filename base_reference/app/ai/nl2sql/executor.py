"""只读 NL2SQL 执行：白名单 SELECT 校验与同步 MySQL 查询。"""

from __future__ import annotations

import os
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pymysql
import sqlparse
from sqlparse.sql import Identifier, IdentifierList, Parenthesis
from sqlparse.tokens import Keyword
from dotenv import load_dotenv

load_dotenv()

ALLOWED_TABLES = frozenset({"students", "classes", "scores", "teachers", "employments"})

FORBIDDEN_KEYWORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "TRUNCATE",
    "REPLACE",
    "GRANT",
    "REVOKE",
    "CALL",
    "LOAD",
    "LOCK",
    "UNLOCK",
    "INTO OUTFILE",
    "INTO DUMPFILE",
    "FOR UPDATE",
)

DEFAULT_MAX_ROWS = int(os.getenv("NL2SQL_MAX_ROWS", "500"))
DEFAULT_TIMEOUT_SEC = int(os.getenv("NL2SQL_QUERY_TIMEOUT_SEC", "5"))


def _normalize_table_name(raw: str | None) -> str | None:
    if not raw:
        return None
    name = raw.strip().strip("`").lower()
    if "." in name:
        name = name.split(".")[-1]
    return name or None


def _identifiers_from_token(token) -> list[str]:
    names: list[str] = []
    if isinstance(token, IdentifierList):
        for ident in token.get_identifiers():
            n = _normalize_table_name(ident.get_real_name())
            if n:
                names.append(n)
    elif isinstance(token, Identifier):
        n = _normalize_table_name(token.get_real_name())
        if n:
            names.append(n)
    elif isinstance(token, Parenthesis):
        inner = token.value.strip()
        if inner.upper().startswith("SELECT"):
            names.extend(_extract_tables_from_sql(inner))
    return names


def _extract_tables_from_sql(sql: str) -> set[str]:
    parsed = sqlparse.parse(sql)
    if not parsed:
        return set()
    stmt = parsed[0]
    tables: set[str] = set()
    from_seen = False
    for token in stmt.tokens:
        if token.ttype is Keyword and token.value.upper() in {
            "FROM",
            "JOIN",
            "INNER JOIN",
            "LEFT JOIN",
            "RIGHT JOIN",
            "CROSS JOIN",
        }:
            from_seen = True
            continue
        if not from_seen:
            continue
        if isinstance(token, (Identifier, IdentifierList, Parenthesis)):
            for name in _identifiers_from_token(token):
                tables.add(name)
            from_seen = False
        elif token.ttype is Keyword:
            from_seen = False
    return tables


def assert_readonly_whitelist_sql(sql: str) -> str | None:
    stripped = sql.strip()
    if not stripped:
        return "SQL 不能为空"
    if len(sqlparse.split(stripped)) > 1:
        return "禁止多条 SQL 语句"
    parsed = sqlparse.parse(stripped)
    if not parsed:
        return "无法解析 SQL"
    stmt = parsed[0]
    if stmt.get_type() != "SELECT":
        return "仅允许 SELECT 语句"

    upper = stripped.upper()
    for kw in FORBIDDEN_KEYWORDS:
        if kw in ("INTO OUTFILE", "INTO DUMPFILE", "FOR UPDATE"):
            if kw in upper:
                return f"禁止 {kw}"
        elif re.search(rf"\b{kw}\b", upper):
            return f"禁止关键字 {kw}"

    tables = _extract_tables_from_sql(stripped)
    if not tables:
        return None
    for table in tables:
        if table.startswith("ai_") or table in {"users", "rbac"}:
            return f"禁止访问表 {table}"
        if table not in ALLOWED_TABLES:
            return f"不允许访问表 {table}"
    return None


def enforce_row_limit(sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> tuple[str, bool]:
    stripped = sql.strip().rstrip(";")
    match = re.search(r"\blimit\s+(\d+)\s*(?:offset\s+\d+)?\s*$", stripped, re.IGNORECASE)
    if not match:
        return f"{stripped} LIMIT {max_rows}", False
    limit_val = int(match.group(1))
    if limit_val <= max_rows:
        return stripped, False
    new_sql = re.sub(
        r"\blimit\s+\d+(\s*(?:offset\s+\d+)?)\s*$",
        rf"LIMIT {max_rows}\1",
        stripped,
        count=1,
        flags=re.IGNORECASE,
    )
    return new_sql, True


def _serialize_cell(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _connect():
    return pymysql.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", "123456"),
        database=os.getenv("DB_NAME", "student_system"),
        charset="utf8mb4",
        read_timeout=DEFAULT_TIMEOUT_SEC,
        write_timeout=DEFAULT_TIMEOUT_SEC,
        connect_timeout=DEFAULT_TIMEOUT_SEC,
        cursorclass=pymysql.cursors.Cursor,
    )


def validate_and_execute_readonly_sql(sql: str) -> dict[str, Any]:
    err = assert_readonly_whitelist_sql(sql)
    if err:
        return {"error": err}
    limited_sql, limit_capped = enforce_row_limit(sql)
    try:
        with _connect() as conn:
            with conn.cursor() as cursor:
                cursor.execute(limited_sql)
                rows_raw = cursor.fetchall()
                columns = [desc[0] for desc in (cursor.description or [])]
    except pymysql.Error as exc:
        return {"error": f"查询失败：{exc.args[0] if exc.args else exc}"}

    rows = [[_serialize_cell(cell) for cell in row] for row in rows_raw]
    row_count = len(rows)
    truncated = limit_capped or row_count >= DEFAULT_MAX_ROWS
    return {
        "columns": columns,
        "rows": rows,
        "row_count": row_count,
        "truncated": truncated,
    }
