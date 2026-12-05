"""行范围改写（架构 4.3，NFR-12）：顾问只看名下客户，经理同理，风控和管理员看全部。

AST 层的用例不连库；resolve_row_scope 用 world（回滚事务里的用户）；执行层用例用已提交的种子客户。
"""

# ruff: noqa: E501  测试里的长 SQL 不折行，保持可读
from __future__ import annotations

import pytest
import sqlglot
from sqlalchemy import text
from sqlglot import exp

from app.ai.nl2sql.catalog import CUSTOMER_SCOPED_VIEWS, views_for_role
from app.ai.nl2sql.guard import SqlRejectedError, check_sql
from app.ai.nl2sql.pipeline import execute_prepared, prepare_sql
from app.ai.nl2sql.scope import RowScope, apply_row_scope, resolve_row_scope, verify_row_scope
from app.core.database import get_ro_engine
from app.core.exceptions import ForbiddenError
from app.core.security.principal import principal_from_user
from app.model.enums import RoleCode

ADVISOR = RowScope(role=RoleCode.ADVISOR, user_id=10, all_customers=False, customer_ids=(3, 7))
MANAGER = RowScope(role=RoleCode.MANAGER, user_id=20, all_customers=False, customer_ids=(5,))
RISK = RowScope(role=RoleCode.RISK_OFFICER, user_id=30, all_customers=True)


def scoped_tables(sql: str) -> list[exp.Table]:
    tree = sqlglot.parse_one(sql, read="mysql")
    return [t for t in tree.find_all(exp.Table) if t.name in CUSTOMER_SCOPED_VIEWS]


def assert_every_view_filtered(final_sql: str, ids: tuple[int, ...]) -> None:
    tables = scoped_tables(final_sql)
    assert tables, final_sql
    expected = f"customer_id IN ({', '.join(str(i) for i in ids)})"
    for t in tables:
        wrapper = t.parent.parent
        assert isinstance(wrapper, exp.Select) and isinstance(wrapper.parent, exp.Subquery), final_sql
        assert wrapper.args["where"].this.sql(dialect="mysql") == expected, final_sql


# ---------------------------------------------------------------------------
# AST 改写
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM v_holdings",
        "SELECT h.shares FROM v_holdings h",
        "SELECT v_holdings.shares FROM v_holdings",
        "SELECT * FROM V_HOLDINGS WHERE customer_id = 999",
        "SELECT * FROM v_holdings WHERE customer_id = 999 OR 1 = 1",
        "SELECT c.customer_name, SUM(h.current_value) FROM v_holdings h JOIN v_customer c ON h.customer_id = c.customer_id GROUP BY c.customer_name",
        "SELECT * FROM v_product p WHERE p.product_id IN (SELECT product_id FROM v_holdings)",
        "SELECT (SELECT COUNT(*) FROM v_transaction) AS n FROM v_product",
        "SELECT customer_id FROM v_customer UNION SELECT customer_id FROM v_work_order",
        "SELECT * FROM (SELECT * FROM v_holdings WHERE customer_id IN (3, 7, 999)) AS h",
        "SELECT * FROM v_customer a JOIN v_customer b ON a.customer_id <> b.customer_id",
        "SELECT * FROM v_risk_assessment WHERE customer_id NOT IN (3)",
    ],
)
def test_advisor_every_customer_view_reference_is_wrapped(sql):
    final = prepare_sql(sql, ADVISOR).final_sql
    # LLM 自己写的条件（如 customer_id = 999、OR 1 = 1）原样保留，但每个视图引用外面一定有本次的过滤
    assert_every_view_filtered(final, (3, 7))


def test_manager_scope_uses_manager_customers():
    final = prepare_sql("SELECT COUNT(*) FROM v_transaction t JOIN v_customer c ON t.customer_id = c.customer_id", MANAGER).final_sql
    assert_every_view_filtered(final, (5,))


def test_alias_and_qualified_columns_survive_rewrite():
    final = prepare_sql("SELECT v_holdings.shares, h2.shares FROM v_holdings JOIN v_holdings h2 ON 1 = 1", ADVISOR).final_sql
    assert "AS v_holdings" in final and "AS h2" in final


def test_views_without_customer_dimension_are_not_rewritten():
    final = prepare_sql("SELECT product_name FROM v_product", ADVISOR).final_sql
    assert final == "SELECT product_name FROM v_product LIMIT 101"
    final = prepare_sql("SELECT employee_name FROM v_employee", ADVISOR).final_sql
    assert "WHERE" not in final


def test_risk_officer_and_admin_are_not_rewritten():
    sql = "SELECT * FROM v_holdings h JOIN v_customer c ON h.customer_id = c.customer_id"
    assert "IN (" not in prepare_sql(sql, RISK).final_sql
    admin = RowScope(role=RoleCode.ADMIN, user_id=40, all_customers=True)
    assert "IN (" not in prepare_sql(sql, admin).final_sql


def test_no_customers_means_no_rows():
    empty = RowScope(role=RoleCode.ADVISOR, user_id=11, all_customers=False, customer_ids=())
    final = prepare_sql("SELECT * FROM v_holdings", empty).final_sql
    assert final == "SELECT * FROM (SELECT * FROM v_holdings WHERE FALSE) AS v_holdings LIMIT 101"


def test_verify_detects_unscoped_tree_and_forged_wrapper():
    views = views_for_role(RoleCode.ADVISOR)
    with pytest.raises(SqlRejectedError):
        verify_row_scope(check_sql("SELECT * FROM v_holdings", views), ADVISOR)
    # LLM 自己写的"过滤子查询"不算数：客户编号不同
    forged = check_sql("SELECT * FROM (SELECT * FROM v_holdings WHERE customer_id IN (3, 7, 999)) AS h", views)
    with pytest.raises(SqlRejectedError):
        verify_row_scope(forged, ADVISOR)
    # 真正改写后的能通过
    verify_row_scope(apply_row_scope(forged, ADVISOR), ADVISOR)


def test_apply_does_not_mutate_input():
    tree = check_sql("SELECT * FROM v_holdings", views_for_role(RoleCode.ADVISOR))
    before = tree.sql()
    apply_row_scope(tree, ADVISOR)
    assert tree.sql() == before


# ---------------------------------------------------------------------------
# 按登录岗位确定可见客户（world：顾问 1、经理 1 名下是客户 1；顾问 2、经理 2 名下是客户 2）
# ---------------------------------------------------------------------------
async def test_resolve_row_scope_by_role(db_session, world):
    u = world.users
    adv1 = await resolve_row_scope(principal_from_user(u["advisor1"]), db_session)
    assert adv1.customer_ids == (u["cust1"].id,) and not adv1.all_customers
    adv2 = await resolve_row_scope(principal_from_user(u["advisor2"]), db_session)
    assert adv2.customer_ids == (u["cust2"].id,)
    mgr1 = await resolve_row_scope(principal_from_user(u["manager1"]), db_session)
    assert mgr1.customer_ids == (u["cust1"].id,)
    mgr2 = await resolve_row_scope(principal_from_user(u["manager2"]), db_session)
    assert mgr2.customer_ids == (u["cust2"].id,)
    assert (await resolve_row_scope(principal_from_user(u["risk"]), db_session)).all_customers
    assert (await resolve_row_scope(principal_from_user(u["admin"]), db_session)).all_customers
    with pytest.raises(ForbiddenError):
        await resolve_row_scope(principal_from_user(u["cust1"]), db_session)


async def test_advisor_query_cannot_see_other_advisors_customers(db_session, world):
    u = world.users
    scope = await resolve_row_scope(principal_from_user(u["advisor1"]), db_session)
    final = prepare_sql("SELECT customer_id, customer_name FROM v_customer WHERE customer_name IN ('张三', '李四')", scope).final_sql
    assert f"customer_id IN ({u['cust1'].id})" in final
    assert str(u["cust2"].id) not in final


# ---------------------------------------------------------------------------
# 真实只读库：用已提交的种子客户，顾问只拿到名下客户
# ---------------------------------------------------------------------------
@pytest.mark.db
async def test_execution_returns_only_scoped_customers():
    async with get_ro_engine().connect() as conn:
        rows = (await conn.execute(text("SELECT customer_id, advisor_id, manager_id FROM v_customer"))).all()
    by_advisor: dict[int, set[int]] = {}
    for cid, adv, _mgr in rows:
        if adv is not None:
            by_advisor.setdefault(int(adv), set()).add(int(cid))
    if len(by_advisor) < 2:
        pytest.skip("种子数据里少于两位有客户的顾问")
    advisor_id, mine = next(iter(sorted(by_advisor.items())))
    others = {int(r[0]) for r in rows} - mine
    scope = RowScope(role=RoleCode.ADVISOR, user_id=advisor_id, all_customers=False, customer_ids=tuple(sorted(mine)))

    # LLM 想绕开：显式查别人、OR 1=1、子查询，都只能拿到名下客户
    for sql in (
        "SELECT customer_id FROM v_customer",
        f"SELECT customer_id FROM v_customer WHERE customer_id IN ({', '.join(str(i) for i in sorted(others))}) OR 1 = 1",  # noqa: S608 - 故意构造的绕过 SQL，交给 guard 和改写
        "SELECT customer_id FROM v_customer WHERE customer_id IN (SELECT customer_id FROM v_customer)",
    ):
        result = await execute_prepared(prepare_sql(sql, scope), scope, use_cache=False)
        got = {int(r[0]) for r in result.rows}
        assert got and got <= mine, sql
        assert not (got & others), sql

    total = await execute_prepared(prepare_sql("SELECT COUNT(*) AS n FROM v_customer", scope), scope, use_cache=False)
    assert total.rows[0][0] == len(mine)
    risk = RowScope(role=RoleCode.RISK_OFFICER, user_id=1, all_customers=True)
    everyone = await execute_prepared(prepare_sql("SELECT COUNT(*) AS n FROM v_customer", risk), risk, use_cache=False)
    assert everyone.rows[0][0] == len(rows)
