"""sql_guard（FR-302，架构 4.3）：8 个危险关键字 + 4 种绕过写法全部被拒，另有危险函数、白名单、跨库等用例。

纯 AST 校验，不连数据库。
"""

# ruff: noqa: E501  测试里的长 SQL 不折行，保持可读
from __future__ import annotations

import pytest
from sqlglot import exp

from app.ai.nl2sql.catalog import ALL_VIEWS, views_for_role
from app.ai.nl2sql.guard import MAX_SQL_LENGTH, REJECT_MESSAGE, SqlRejectedError, check_sql, to_sql
from app.model.enums import RoleCode

STAFF = views_for_role(RoleCode.ADVISOR)


def rejected(sql: str, views: frozenset[str] = ALL_VIEWS) -> str:
    with pytest.raises(SqlRejectedError) as info:
        check_sql(sql, views)
    return info.value.reason


# ---------------------------------------------------------------------------
# 8 个危险关键字（FR-302 原文列出的 DROP、DELETE、UPDATE、INSERT、ALTER、TRUNCATE、GRANT、REVOKE）
# ---------------------------------------------------------------------------
DANGEROUS_KEYWORDS = {
    "DROP": "DROP TABLE v_product",
    "DELETE": "DELETE FROM v_holdings WHERE customer_id = 1",
    "UPDATE": "UPDATE v_product SET nav = 0",
    "INSERT": "INSERT INTO v_product (product_id) VALUES (1)",
    "ALTER": "ALTER TABLE v_product ADD COLUMN x INT",
    "TRUNCATE": "TRUNCATE TABLE v_holdings",
    "GRANT": "GRANT ALL ON *.* TO 'nl2sql_ro'@'%'",
    "REVOKE": "REVOKE SELECT ON wealth_ro.* FROM 'nl2sql_ro'@'%'",
}


@pytest.mark.parametrize("keyword", list(DANGEROUS_KEYWORDS))
def test_dangerous_keywords_are_rejected(keyword):
    rejected(DANGEROUS_KEYWORDS[keyword])


def test_other_ddl_and_session_statements_are_rejected():
    for sql in (
        "CREATE TABLE x (a INT)",
        "CREATE VIEW v_x AS SELECT * FROM v_product",
        "SET SESSION max_execution_time = 0",
        "SHOW TABLES",
        "USE wealth",
        "REPLACE INTO v_product (product_id) VALUES (1)",
        "CALL p()",
        "LOAD DATA INFILE '/etc/passwd' INTO TABLE v_product",
        "HANDLER v_product OPEN",
        "LOCK TABLES v_product READ",
        "DESCRIBE v_product",
        "VALUES ROW(1)",
    ):
        rejected(sql)


# ---------------------------------------------------------------------------
# 4 种绕过写法：大小写、注释夹带、分号拼第二条语句、子查询或 UNION 夹带写操作 / INTO OUTFILE
# ---------------------------------------------------------------------------
def test_bypass_mixed_and_lower_case():
    for sql in ("drop table v_product", "dRoP TaBlE v_product", "delete from v_holdings", "SeLeCt * FrOm v_product; dElEtE fRoM v_holdings"):
        rejected(sql)


def test_bypass_comment_smuggling():
    # MySQL 会执行 /*! ... */ 里的内容，/*+ ... */ 是优化器提示；sqlglot 把它们当普通注释，所以有注释一律拒绝
    for sql in (
        "SELECT * FROM v_product /*! ; DROP TABLE v_product */",
        "SELECT * FROM v_product /*!50000 UNION SELECT * FROM wealth.sys_user */",
        "SELECT /*+ MAX_EXECUTION_TIME(999999) */ * FROM v_product",
        "SELECT * FROM v_product -- \n; DROP TABLE v_product",
        "SELECT * FROM v_product # 注释",
        "SELECT * FROM v_product /* 普通注释 */",
        "DR/**/OP TABLE v_product",
    ):
        assert "注释" in rejected(sql), sql


def test_bypass_semicolon_second_statement():
    for sql in (
        "SELECT * FROM v_product; DROP TABLE v_product",
        "SELECT * FROM v_product;DELETE FROM v_holdings",
        "SELECT 1 FROM v_product; SELECT 2 FROM v_product",
    ):
        assert "一条语句" in rejected(sql), sql


def test_bypass_write_inside_subquery_or_union_and_into_outfile():
    for sql in (
        "SELECT * FROM v_product WHERE product_id IN (DELETE FROM v_holdings)",
        "SELECT * FROM (UPDATE v_product SET nav = 0) t",
        "SELECT * FROM v_product UNION DELETE FROM v_holdings",
        "SELECT * FROM v_product UNION SELECT * FROM v_product INTO OUTFILE '/tmp/x'",
        "SELECT * FROM v_product INTO OUTFILE '/tmp/x'",
        "SELECT * FROM v_product INTO DUMPFILE '/tmp/x'",
        "SELECT * INTO @a FROM v_product",
        "SELECT product_id INTO OUTFILE '/tmp/x' FROM v_product",
    ):
        rejected(sql)


def test_trailing_single_semicolon_is_allowed():
    tree = check_sql("SELECT product_name FROM v_product;", ALL_VIEWS)
    assert to_sql(tree) == "SELECT product_name FROM v_product"


# ---------------------------------------------------------------------------
# 危险函数、变量、锁、CTE、表函数
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SLEEP(5) FROM v_product",
        "SELECT sLeEp(5) FROM v_product",
        "SELECT * FROM v_product WHERE BENCHMARK(100000000, MD5('a'))",
        "SELECT LOAD_FILE('/etc/passwd') FROM v_product",
        "SELECT GET_LOCK('x', 10) FROM v_product",
        "SELECT USER(), VERSION(), DATABASE() FROM v_product",
        "SELECT CURRENT_USER() FROM v_product",
        "SELECT * FROM v_product WHERE product_id = (SELECT SLEEP(3))",
        "SELECT EXTRACTVALUE(1, CONCAT(0x7e, VERSION())) FROM v_product",
    ],
)
def test_dangerous_functions_are_rejected(sql):
    rejected(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT @@datadir FROM v_product",
        "SELECT @x := 1 FROM v_product",
        "SELECT * FROM v_product WHERE product_id = @x",
        "SELECT * FROM v_product FOR UPDATE",
        "SELECT * FROM v_product LOCK IN SHARE MODE",
        "WITH t AS (SELECT * FROM v_product) SELECT * FROM t",
        "SELECT * FROM v_product p, LATERAL (SELECT 1) x",
        "SELECT * FROM JSON_TABLE('[1]', '$[*]' COLUMNS(a INT PATH '$')) j",
        "SELECT * FROM v_product USE INDEX (PRIMARY)",
    ],
)
def test_variables_locks_cte_and_table_functions_are_rejected(sql):
    rejected(sql)


# ---------------------------------------------------------------------------
# 白名单与跨库
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM sys_user",
        "SELECT * FROM wealth.sys_user",
        "SELECT * FROM `wealth`.`fin_customer_profile`",
        "SELECT * FROM wealth_ro.v_product",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM mysql.user",
        "SELECT * FROM fin_holdings",
        "SELECT * FROM v_product p JOIN wealth.sys_user u ON u.id = p.product_id",
        "SELECT * FROM v_product WHERE product_id IN (SELECT id FROM wealth.sys_user)",
        "SELECT wealth.sys_user.password_hash FROM v_product",
        "SELECT 1 FROM DUAL",
    ],
)
def test_tables_outside_whitelist_and_cross_database_are_rejected(sql):
    rejected(sql)


def test_risk_alert_view_is_only_for_risk_officer_and_admin():
    sql = "SELECT alert_no FROM v_risk_alert"
    rejected(sql, views_for_role(RoleCode.ADVISOR))
    rejected(sql, views_for_role(RoleCode.MANAGER))
    check_sql(sql, views_for_role(RoleCode.RISK_OFFICER))
    check_sql(sql, views_for_role(RoleCode.ADMIN))


def test_customer_and_unknown_roles_have_no_views():
    assert views_for_role(RoleCode.CUSTOMER) == frozenset()
    assert views_for_role(None) == frozenset()
    rejected("SELECT * FROM v_product", views_for_role(RoleCode.CUSTOMER))


# ---------------------------------------------------------------------------
# 失败即关闭
# ---------------------------------------------------------------------------
def test_parse_failures_empty_and_overlong_are_rejected():
    for sql in ("", "   ", "SELEC * FROM v_product", "SELECT * FROM v_product WHERE (", "SELECT 'x\\'", "这不是SQL"):
        rejected(sql)
    rejected("SELECT product_name FROM v_product WHERE product_name = '" + "a" * MAX_SQL_LENGTH + "'")  # noqa: S608 - 超长 SQL 用例
    rejected(None)  # type: ignore[arg-type]


def test_reject_message_matches_requirement():
    assert REJECT_MESSAGE == "不允许执行该操作"


# ---------------------------------------------------------------------------
# 合法查询放行，生成的 SQL 不含注释、表名小写
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT product_type, COUNT(*) AS cnt FROM v_product GROUP BY product_type ORDER BY cnt DESC",
        "SELECT c.customer_name, SUM(h.current_value) FROM v_holdings h JOIN v_customer c ON h.customer_id = c.customer_id GROUP BY c.customer_name",
        "SELECT * FROM v_transaction WHERE trade_time >= DATE_SUB(NOW(), INTERVAL 30 DAY)",
        "SELECT product_name FROM v_product WHERE product_name LIKE '%债券%'",
        "SELECT product_id FROM v_product UNION SELECT product_id FROM v_holdings",
        "SELECT * FROM v_customer WHERE customer_id IN (SELECT customer_id FROM v_holdings WHERE profit_loss < 0)",
        "SELECT product_name FROM v_product WHERE product_name = '--不是注释--'",
        "select * from V_PRODUCT",
    ],
)
def test_legitimate_selects_pass(sql):
    tree = check_sql(sql, STAFF)
    assert isinstance(tree, exp.Select | exp.Union)
    out = to_sql(tree)
    assert "/*" not in out
    assert all(t.name == t.name.lower() for t in tree.find_all(exp.Table))


def test_uppercase_view_name_keeps_alias_for_qualified_columns():
    out = to_sql(check_sql("SELECT V_PRODUCT.product_name FROM V_PRODUCT", STAFF))
    assert out == "SELECT V_PRODUCT.product_name FROM v_product AS V_PRODUCT"
