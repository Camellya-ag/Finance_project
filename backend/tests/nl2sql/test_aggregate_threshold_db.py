"""人数门槛的端到端验证（OQ-38）：一位客户 3 条持仓 JOIN 后凑满 3 行，按年龄分组时这一组必须被过滤。

数据在回滚事务里造。只读账号 nl2sql_ro 看不到未提交的行，app_rw 又没有 wealth_ro 的权限，
所以把 prepare_sql 产出的最终 SQL 里的视图换成 02_readonly_and_accounts.sql 里同名视图的定义（派生表），
在测试会话的连接上执行：语义与视图相同，又能看到本事务里的数据。只读查询，不写库之外的任何东西。
"""

# ruff: noqa: E501  测试里的长 SQL 不折行，保持可读
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

from app.ai.nl2sql.pipeline import prepare_sql
from app.ai.nl2sql.scope import RowScope
from app.model.entities import FinCustomerProfile, FinHoldings, FinProduct, SysUser
from app.model.enums import RoleCode
from tests.conftest import _TEST_HASH

pytestmark = pytest.mark.db

ANALYST = RowScope(role=RoleCode.ANALYST, user_id=1, all_customers=True)
VIEWS_SQL = Path(__file__).resolve().parents[2] / "sql" / "02_readonly_and_accounts.sql"
_VIEW_RE = re.compile(r"CREATE OR REPLACE SQL SECURITY DEFINER VIEW (\w+) AS\s+(SELECT.*?);", re.S)
LONELY_AGE = 110  # 种子数据里没有这个年龄，这一组只有本测试造的那一位客户
LONELY_BIRTH = date(date.today().year - LONELY_AGE, 1, 1)

BY_AGE = "SELECT c.age, AVG(h.current_value) AS avg_value, COUNT(*) AS n FROM v_holdings h JOIN v_customer c ON h.customer_id = c.customer_id GROUP BY c.age"
BY_RISK = "SELECT risk_level_code, COUNT(*) AS cnt FROM v_customer GROUP BY risk_level_code"


def _inline_views(sql: str) -> str:
    defs = {name: sqlglot.parse_one(body, read="mysql") for name, body in _VIEW_RE.findall(VIEWS_SQL.read_text(encoding="utf-8"))}
    tree = sqlglot.parse_one(sql, read="mysql")
    for table in list(tree.find_all(exp.Table)):
        view = str(table.name).lower()
        if view in defs:
            table.replace(defs[view].copy().subquery(alias=table.alias_or_name))
    return tree.sql(dialect="mysql")


async def _run(db_session, sql: str) -> list[tuple]:
    conn = await db_session.connection()
    result = await conn.exec_driver_sql(_inline_views(sql), execution_options={"no_parameters": True})
    return [tuple(r) for r in result.fetchall()]


def _customer(username: str, birth: date) -> SysUser:
    return SysUser(username=username, password_hash=_TEST_HASH, user_type="CUSTOMER", customer_level="普通", real_name="门槛测试", birth_date=birth)


@pytest.fixture
async def lonely_customer(db_session):
    """一位 110 岁的客户持有 3 只产品；另造 3 位 C3 客户，保证按风险等级计数时 C3 至少 3 人。"""
    products = [
        FinProduct(product_code=f"T-AGG-{i}", product_name=f"门槛测试产品{i}", product_type="货币基金", risk_level="R1")
        for i in range(3)
    ]
    lonely = _customer("t_agg_lonely", LONELY_BIRTH)
    others = [_customer(f"t_agg_c3_{i}", date(1980, 1, 1)) for i in range(3)]
    db_session.add_all([*products, lonely, *others])
    await db_session.flush()
    db_session.add_all(
        [FinCustomerProfile(customer_id=u.id, risk_level="平衡型", risk_level_code="C3") for u in [lonely, *others]]
        + [FinHoldings(customer_id=lonely.id, product_id=p.id, shares=Decimal("100"), current_value=Decimal("1000.00")) for p in products]
    )
    await db_session.flush()
    return lonely


async def test_one_customer_with_three_holdings_is_filtered_out(db_session, lonely_customer):
    final = prepare_sql(BY_AGE, ANALYST).final_sql
    assert "HAVING COUNT(DISTINCT c.customer_id) >= 3" in final
    rows = await _run(db_session, final)
    assert all(row[0] != LONELY_AGE for row in rows)
    # 对照：只按行数设门槛时，这一组（1 位客户、3 行）会出现，说明数据确实能凑满 3 行
    by_rows = await _run(db_session, final.replace("COUNT(DISTINCT c.customer_id) >= 3", "COUNT(*) >= 3"))
    assert (LONELY_AGE, 3) in {(row[0], row[2]) for row in by_rows}


async def test_risk_level_count_still_returns(db_session, lonely_customer):
    rows = dict(await _run(db_session, prepare_sql(BY_RISK, ANALYST).final_sql))
    assert rows.get("C3", 0) >= 4  # 本测试造了 4 位 C3 客户
    assert all(n >= 3 for n in rows.values())
