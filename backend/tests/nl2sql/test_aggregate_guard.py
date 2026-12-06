"""内部员工的聚合校验（OQ-38，aggregate_guard）：查明细被拒、查汇总通过、人数门槛注入与复检。

纯 AST 校验，不连数据库。prepare_sql 用内部员工的行范围（全部客户）走完整的校验链。
"""

# ruff: noqa: E501  测试里的长 SQL 不折行，保持可读
from __future__ import annotations

import pytest
import sqlglot

from app.ai.nl2sql.aggregate_guard import (
    SENSITIVE_COLUMNS,
    THRESHOLD_SQL,
    AggregateRejectedError,
    enforce_aggregate,
    verify_aggregate,
)
from app.ai.nl2sql.catalog import requires_aggregate, views_for_role
from app.ai.nl2sql.guard import SqlRejectedError, check_sql, to_sql
from app.ai.nl2sql.pipeline import prepare_sql
from app.ai.nl2sql.scope import RowScope
from app.model.enums import RoleCode

ANALYST = RowScope(role=RoleCode.ANALYST, user_id=1, all_customers=True)
RISK = RowScope(role=RoleCode.RISK_OFFICER, user_id=2, all_customers=True)


def _reject_reason(sql: str) -> str:
    with pytest.raises(AggregateRejectedError) as info:
        prepare_sql(sql, ANALYST)
    return info.value.reason


# ---------------------------------------------------------------------------
# 角色与白名单
# ---------------------------------------------------------------------------
def test_only_analyst_is_aggregate_only():
    assert requires_aggregate(RoleCode.ANALYST)
    for role in (RoleCode.ADVISOR, RoleCode.MANAGER, RoleCode.RISK_OFFICER, RoleCode.ADMIN, RoleCode.CUSTOMER, None):
        assert not requires_aggregate(role)


def test_analyst_view_whitelist_excludes_work_orders_alerts_and_people():
    assert views_for_role(RoleCode.ANALYST) == {"v_customer", "v_holdings", "v_transaction", "v_product"}
    for view in ("v_work_order", "v_risk_alert", "v_risk_assessment", "v_employee"):
        with pytest.raises(SqlRejectedError):
            prepare_sql(f"SELECT COUNT(*) FROM {view}", ANALYST)  # noqa: S608 - 视图名是上面写死的常量


def test_identifier_list_covers_customer_identity_and_record_numbers():
    assert {"customer_id", "customer_name", "id_card", "phone", "bank_card", "transaction_no", "account_no"} <= SENSITIVE_COLUMNS


# ---------------------------------------------------------------------------
# 查明细被拒
# ---------------------------------------------------------------------------
DETAIL_REJECTED = {
    "SELECT *": "SELECT * FROM v_customer",
    "t.*": "SELECT c.*, COUNT(*) FROM v_customer c GROUP BY c.risk_level",
    "选 customer_id": "SELECT customer_id FROM v_customer",
    "选姓名": "SELECT customer_name, risk_level FROM v_customer",
    "选姓名带聚合": "SELECT customer_name, COUNT(*) FROM v_customer GROUP BY customer_name",
    "按 customer_id 分组": "SELECT COUNT(*) AS n FROM v_holdings GROUP BY customer_id",
    "按序号指向姓名分组": "SELECT customer_name, COUNT(*) FROM v_customer GROUP BY 1",
    "别名伪装分组列": "SELECT risk_level AS customer_id, COUNT(*) FROM v_customer GROUP BY customer_id",
    "非聚合明细列": "SELECT risk_level, total_assets FROM v_customer",
    "未分组的普通列": "SELECT risk_level, COUNT(*) FROM v_customer",
    "交易流水号": "SELECT transaction_no, SUM(amount) FROM v_transaction GROUP BY transaction_no",
    "UNION 夹带明细": "SELECT risk_level, COUNT(*) FROM v_customer GROUP BY risk_level UNION ALL SELECT customer_name, 1 FROM v_customer",
    "UNION 子查询换列名": "SELECT k, COUNT(*) FROM (SELECT product_type AS k FROM v_product UNION ALL SELECT customer_name FROM v_customer) t GROUP BY k",
    "UNION 分支 SELECT *": "SELECT COUNT(*) FROM (SELECT * FROM v_product UNION ALL SELECT * FROM v_product) t",
    "子查询明细外层不聚合": "SELECT t.customer_name FROM (SELECT customer_name FROM v_customer) t",
    "子查询别名换名": "SELECT x, COUNT(*) FROM (SELECT customer_name AS x FROM v_customer) t GROUP BY x",
    "派生表列名清单": "SELECT x, COUNT(*) FROM (SELECT customer_name FROM v_customer) AS t(x) GROUP BY x",
    "按客户编号筛选": "SELECT SUM(current_value) FROM v_holdings WHERE customer_id = 5",
    "按姓名筛选": "SELECT SUM(h.current_value) FROM v_holdings h JOIN v_customer c ON h.customer_id = c.customer_id WHERE c.customer_name = '张三'",
    "姓名模糊匹配": "SELECT COUNT(*) FROM v_customer WHERE customer_name LIKE '张%'",
    "IN 字面量名单": "SELECT COUNT(*) FROM v_customer WHERE customer_id IN (1, 2)",
    "CASE 里认客户": "SELECT SUM(CASE WHEN customer_id = 5 THEN amount ELSE 0 END) AS s FROM v_transaction",
    "MAX 取姓名": "SELECT risk_level, MAX(customer_name) FROM v_customer GROUP BY risk_level",
    "函数包装姓名": "SELECT SUBSTR(customer_name, 1, 1) AS s, COUNT(*) FROM v_customer GROUP BY s",
    "窗口函数": "SELECT risk_level, COUNT(*) OVER (PARTITION BY risk_level) AS n FROM v_customer",
    "GROUP_CONCAT 姓名": "SELECT risk_level, GROUP_CONCAT(customer_name) FROM v_customer GROUP BY risk_level",
    "标量子查询带出姓名": "SELECT COUNT(*) AS n, (SELECT customer_name FROM v_customer LIMIT 1) AS who FROM v_product",
    "子查询姓名作条件": "SELECT COUNT(*) FROM v_product WHERE (SELECT customer_name FROM v_customer ORDER BY customer_id LIMIT 1) LIKE '张%'",
    "字面量 IN 姓名子查询": "SELECT COUNT(*) FROM v_product WHERE '张三' IN (SELECT customer_name FROM v_customer)",
    "不聚合的 DISTINCT": "SELECT DISTINCT risk_level FROM v_customer",
}


@pytest.mark.parametrize("case", list(DETAIL_REJECTED))
def test_detail_queries_are_rejected(case):
    _reject_reason(DETAIL_REJECTED[case])


def test_rejection_is_a_sql_guard_rejection():
    assert issubclass(AggregateRejectedError, SqlRejectedError)  # 调用方按 guard 拒绝处理：不执行 SQL


# ---------------------------------------------------------------------------
# 查汇总通过（并自动加人数门槛）
# ---------------------------------------------------------------------------
AGGREGATE_ALLOWED = {
    "按风险等级计数": "SELECT risk_level_code, risk_level, COUNT(*) AS cnt FROM v_customer GROUP BY risk_level_code, risk_level ORDER BY risk_level_code",
    "按产品类型合计金额": "SELECT p.product_type, SUM(h.current_value) AS total_value FROM v_holdings h JOIN v_product p ON h.product_id = p.product_id WHERE h.status = '持有中' GROUP BY p.product_type ORDER BY total_value DESC",
    "按月份统计笔数": "SELECT DATE_FORMAT(trade_time, '%Y-%m') AS month, COUNT(*) AS cnt FROM v_transaction GROUP BY month ORDER BY month",
    "按月份表达式分组": "SELECT DATE_FORMAT(trade_time, '%Y-%m'), COUNT(*) FROM v_transaction GROUP BY DATE_FORMAT(trade_time, '%Y-%m')",
    "AVG": "SELECT AVG(total_assets) AS avg_assets FROM v_customer",
    "ROUND(SUM()/COUNT())": "SELECT ROUND(SUM(amount) / COUNT(*), 2) AS avg_amount FROM v_transaction WHERE transaction_type = '申购'",
    "数客户人数": "SELECT p.product_type, COUNT(DISTINCT h.customer_id) AS holders FROM v_holdings h JOIN v_product p ON h.product_id = p.product_id GROUP BY p.product_type",
    "占比（标量子查询分母）": "SELECT risk_level_code, ROUND(COUNT(*) * 100 / (SELECT COUNT(*) FROM v_customer), 2) AS pct FROM v_customer GROUP BY risk_level_code",
    "子查询按客户汇总外层再平均": "SELECT AVG(t.v) AS avg_value FROM (SELECT customer_id, SUM(current_value) AS v FROM v_holdings GROUP BY customer_id) t",
    "IN 子查询半连接": "SELECT COUNT(*) FROM v_customer WHERE customer_id IN (SELECT customer_id FROM v_holdings WHERE status = '持有中')",
    "左连接找没有持仓的客户": "SELECT COUNT(*) FROM v_customer c LEFT JOIN v_holdings h ON c.customer_id = h.customer_id WHERE h.customer_id IS NULL",
    "按顾问编号分组": "SELECT advisor_id, COUNT(*) AS cnt FROM v_customer GROUP BY advisor_id",
    "常量标签": "SELECT '全部' AS scope, COUNT(*) AS n, MIN(age) AS youngest, MAX(age) AS oldest FROM v_customer",
    "UNION 每支都是汇总": "SELECT '申购' AS t, SUM(amount) AS s FROM v_transaction WHERE transaction_type = '申购' UNION ALL SELECT '赎回', SUM(amount) FROM v_transaction WHERE transaction_type = '赎回'",
}


@pytest.mark.parametrize("case", list(AGGREGATE_ALLOWED))
def test_aggregate_queries_pass_with_threshold(case):
    final = prepare_sql(AGGREGATE_ALLOWED[case], ANALYST).final_sql
    branches = final.count("UNION ALL") + 1
    assert final.count(THRESHOLD_SQL) == branches  # 每个最外层 SELECT 一个门槛，子查询里不加
    assert final.endswith("LIMIT 101")


# ---------------------------------------------------------------------------
# 小于 3 的组：注入 HAVING COUNT(*) >= 3
# ---------------------------------------------------------------------------
def test_threshold_is_injected_for_grouped_and_ungrouped():
    grouped = prepare_sql("SELECT risk_level, COUNT(*) AS n FROM v_customer GROUP BY risk_level", ANALYST).final_sql
    assert grouped == "SELECT risk_level, COUNT(*) AS n FROM v_customer GROUP BY risk_level HAVING COUNT(*) >= 3 LIMIT 101"
    whole = prepare_sql("SELECT SUM(amount) AS s FROM v_transaction", ANALYST).final_sql
    assert whole == "SELECT SUM(amount) AS s FROM v_transaction HAVING COUNT(*) >= 3 LIMIT 101"


def test_existing_having_with_or_cannot_bypass_threshold():
    final = prepare_sql("SELECT risk_level, COUNT(*) FROM v_customer GROUP BY risk_level HAVING COUNT(*) > 0 OR 1 = 1", ANALYST).final_sql
    assert "HAVING (COUNT(*) > 0 OR 1 = 1) AND COUNT(*) >= 3" in final


def test_verify_requires_threshold_on_every_outer_select():
    views = views_for_role(RoleCode.ANALYST)
    plain = check_sql("SELECT risk_level, COUNT(*) FROM v_customer GROUP BY risk_level", views)
    with pytest.raises(AggregateRejectedError, match="人数门槛"):
        verify_aggregate(plain)
    # 门槛藏在 OR 里不算
    weak = check_sql("SELECT risk_level, COUNT(*) FROM v_customer GROUP BY risk_level HAVING COUNT(*) >= 3 OR 1 = 1", views)
    with pytest.raises(AggregateRejectedError):
        verify_aggregate(weak)
    # UNION 只有一支带门槛也不算
    half = check_sql("SELECT COUNT(*) FROM v_customer HAVING COUNT(*) >= 3 UNION ALL SELECT COUNT(*) FROM v_product", views)
    with pytest.raises(AggregateRejectedError):
        verify_aggregate(half)
    verify_aggregate(sqlglot.parse_one(to_sql(enforce_aggregate(plain)), read="mysql"))


def test_enforce_does_not_modify_input():
    tree = check_sql("SELECT COUNT(*) FROM v_customer", views_for_role(RoleCode.ANALYST))
    before = to_sql(tree)
    enforce_aggregate(tree)
    assert to_sql(tree) == before


# ---------------------------------------------------------------------------
# 非内部员工不受影响
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("sql", ["SELECT * FROM v_customer", "SELECT customer_id, customer_name FROM v_customer WHERE customer_id = 5"])
def test_other_roles_are_not_aggregate_checked(sql):
    final = prepare_sql(sql, RISK).final_sql
    assert "HAVING" not in final
