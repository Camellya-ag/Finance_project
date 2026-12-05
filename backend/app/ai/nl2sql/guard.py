"""sql_guard：LLM 生成的 SQL 在执行前的 AST 校验（架构 4.3，FR-302）。

    check_sql(sql, allowed_views) -> exp.Query | raise SqlRejectedError

规则（任何一条不满足即拒绝，解析失败也拒绝，不回退到正则放行）：
1. 用 sqlglot 的 MySQL 方言分词、解析。分词时发现任何注释即拒绝：MySQL 会执行 /*! ... */ 里的内容，
   /*+ ... */ 是优化器提示（可改 MAX_EXECUTION_TIME），sqlglot 却把它们当普通注释，所以不能只靠 AST。
2. 恰好一条语句，根节点是 SELECT，或全部由 SELECT 组成的 UNION。分号拼接第二条语句、
   DROP / DELETE / UPDATE / INSERT / ALTER / TRUNCATE / CREATE / GRANT / REVOKE 等都在这里被拒。
3. AST 里不得出现 INTO（含 OUTFILE、DUMPFILE、@变量）、FOR UPDATE / LOCK IN SHARE MODE、
   WITH、LATERAL、表函数、用户变量与系统变量（@x、@@x、:=）、索引提示。
4. 不得调用 SLEEP、BENCHMARK、LOAD_FILE、GET_LOCK 等危险函数和 USER()、VERSION() 等环境信息函数。
5. 表引用只能是本角色可用的 wealth_ro 视图，不带库名；列引用也不能带库名。表名按小写比较
   （Windows 上 MySQL 表名不区分大小写，V_HOLDINGS 也是 v_holdings）。

调用方执行的始终是校验过的 AST 重新生成的 SQL（不含注释），不是 LLM 的原文。
"""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.dialects.mysql import MySQL
from sqlglot.errors import SqlglotError

REJECT_MESSAGE = "不允许执行该操作"
MAX_SQL_LENGTH = 4000
DIALECT = "mysql"

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class SqlRejectedError(Exception):
    """sql_guard 拒绝。reason 只写日志和审计，用户看到的一律是 REJECT_MESSAGE。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _classes(*names: str) -> tuple[type[exp.Expression], ...]:
    """按名字取 sqlglot 的节点类；某个版本没有的类跳过（缺一个类不影响其余规则）。"""
    return tuple(c for c in (getattr(exp, n, None) for n in names) if isinstance(c, type))


# 写操作、DDL、权限、会话控制类语句（出现在 AST 任何位置都拒绝）
_STATEMENT_NODES = _classes(
    "Insert",
    "Update",
    "Delete",
    "Merge",
    "Drop",
    "Create",
    "Alter",
    "AlterColumn",
    "TruncateTable",
    "Grant",
    "Revoke",
    "Set",
    "Use",
    "Show",
    "Describe",
    "Command",
    "Transaction",
    "Commit",
    "Rollback",
    "Kill",
    "Pragma",
    "LoadData",
    "Copy",
    "Analyze",
    "Cache",
    "Uncache",
    "Refresh",
    "Comment",
    "Execute",
)
# SELECT 里的危险或不需要的结构
_FORBIDDEN_NODES = _classes(
    "Into",
    "Lock",
    "Hint",
    "With",
    "CTE",
    "Recursive",
    "Lateral",
    "Unnest",
    "TableSample",
    "JSONTable",
    "Parameter",
    "SessionParameter",
    "Placeholder",
    "PropertyEQ",
    "IndexTableHint",
    "Values",
    "Fetch",
    "Intersect",
    "Except",
)

# 危险函数与环境信息函数（按函数名，大小写不敏感）
FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset(
    {
        "SLEEP",
        "BENCHMARK",
        "LOAD_FILE",
        "GET_LOCK",
        "RELEASE_LOCK",
        "RELEASE_ALL_LOCKS",
        "IS_FREE_LOCK",
        "IS_USED_LOCK",
        "MASTER_POS_WAIT",
        "SOURCE_POS_WAIT",
        "WAIT_FOR_EXECUTED_GTID_SET",
        "WAIT_UNTIL_SQL_THREAD_AFTER_GTIDS",
        "USER",
        "CURRENT_USER",
        "SESSION_USER",
        "SYSTEM_USER",
        "CURRENT_ROLE",
        "DATABASE",
        "SCHEMA",
        "CURRENT_SCHEMA",
        "VERSION",
        "CONNECTION_ID",
        "LAST_INSERT_ID",
        "ROW_COUNT",
        "FOUND_ROWS",
        "ROLES_GRAPHML",
        "STATEMENT_DIGEST",
        "STATEMENT_DIGEST_TEXT",
        "VALIDATE_PASSWORD_STRENGTH",
        "PS_CURRENT_THREAD_ID",
        "PS_THREAD_ID",
        "NAME_CONST",
        "EXTRACTVALUE",
        "UPDATEXML",
        "JSON_TABLE",
    }
)


def _function_names(node: exp.Func) -> set[str]:
    names = {n.upper() for n in type(node).sql_names()}
    if isinstance(node, exp.Anonymous):
        names.add(str(node.name).upper())
    return names


def _check_comments(sql: str) -> None:
    try:
        tokens = MySQL().tokenize(sql)
    except SqlglotError as exc:
        raise SqlRejectedError(f"无法分词: {type(exc).__name__}") from None
    if any(t.comments for t in tokens):
        raise SqlRejectedError("SQL 里有注释或优化器提示")


def _check_root(root: exp.Expression) -> None:
    if isinstance(root, exp.Select):
        return
    if isinstance(root, exp.Union):
        for side in (root.left, root.right):
            _check_root(side)
        return
    raise SqlRejectedError(f"只允许 SELECT，实际是 {type(root).__name__}")


def _check_table(table: exp.Table, allowed_views: frozenset[str]) -> None:
    if not isinstance(table.this, exp.Identifier):
        raise SqlRejectedError("不允许表函数或表达式作为表")
    if table.args.get("db") is not None or table.args.get("catalog") is not None:
        raise SqlRejectedError("不允许带库名引用（跨库）")
    name = str(table.name)
    if not _IDENT_RE.match(name):
        raise SqlRejectedError("表名含非法字符")
    if name.lower() not in allowed_views:
        raise SqlRejectedError(f"表 {name} 不在白名单内")


def _check_column(column: exp.Column) -> None:
    if column.args.get("db") is not None or column.args.get("catalog") is not None:
        raise SqlRejectedError("不允许带库名引用列（跨库）")


def check_sql(sql: str, allowed_views: frozenset[str]) -> exp.Query:
    """通过时返回解析出的 AST（副本，调用方可以改写）；不通过抛 SqlRejectedError。"""
    if not isinstance(sql, str) or not sql.strip():
        raise SqlRejectedError("SQL 为空")
    if len(sql) > MAX_SQL_LENGTH:
        raise SqlRejectedError("SQL 过长")
    if not allowed_views:
        raise SqlRejectedError("当前角色没有可查询的视图")
    _check_comments(sql)
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except SqlglotError as exc:
        raise SqlRejectedError(f"无法解析: {type(exc).__name__}") from None
    if len(statements) != 1:
        raise SqlRejectedError(f"只允许一条语句，实际 {len(statements)} 条")
    root = statements[0]
    _check_root(root)

    for node in root.walk():
        if isinstance(node, _STATEMENT_NODES):
            raise SqlRejectedError(f"不允许的语句 {type(node).__name__}")
        if isinstance(node, _FORBIDDEN_NODES):
            raise SqlRejectedError(f"不允许的结构 {type(node).__name__}")
        if isinstance(node, exp.Table):
            _check_table(node, allowed_views)
        elif isinstance(node, exp.Column):
            _check_column(node)
        elif isinstance(node, exp.Func):
            hit = _function_names(node) & FORBIDDEN_FUNCTIONS
            if hit:
                raise SqlRejectedError(f"不允许调用函数 {sorted(hit)[0]}")
    assert isinstance(root, exp.Query)  # noqa: S101 - _check_root 已保证
    tree = root.copy()
    # 表名统一成小写，执行时不依赖 MySQL 的 lower_case_table_names；别名保持原样，原 SQL 里的限定列照常可用
    for table in tree.find_all(exp.Table):
        if not table.alias and str(table.name) != str(table.name).lower():
            table.set("alias", exp.TableAlias(this=exp.to_identifier(str(table.name))))
        table.set("this", exp.to_identifier(str(table.name).lower()))
    return tree


def to_sql(tree: exp.Expression) -> str:
    """AST → 要执行的 SQL。不带注释，MySQL 方言。"""
    return tree.sql(dialect=DIALECT, comments=False)


def referenced_views(tree: exp.Expression) -> frozenset[str]:
    return frozenset(str(t.name).lower() for t in tree.find_all(exp.Table))
