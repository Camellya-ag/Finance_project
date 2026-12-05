"""限行（FR-303）与结果缓存（FR-305）。

限行的 AST 用例不连库；150 行截断、LIMIT 20、超时、缓存命中用已提交的产品种子数据跑真实只读库。
"""

# ruff: noqa: E501  测试里的长 SQL 不折行，保持可读
from __future__ import annotations

import pytest
from redis.exceptions import RedisError
from sqlalchemy import text

from app.ai.nl2sql import cache
from app.ai.nl2sql.catalog import views_for_role
from app.ai.nl2sql.executor import MAX_ROWS, QueryExecutionError, QueryTimeoutError, enforce_row_limit, to_jsonable
from app.ai.nl2sql.guard import SqlRejectedError, check_sql, to_sql
from app.ai.nl2sql.pipeline import execute_prepared, prepare_sql
from app.ai.nl2sql.scope import RowScope
from app.core.config import get_settings
from app.core.database import get_ro_engine
from app.model.enums import RoleCode

RISK = RowScope(role=RoleCode.RISK_OFFICER, user_id=30, all_customers=True)
ADMIN = RowScope(role=RoleCode.ADMIN, user_id=40, all_customers=True)
ADVISOR = RowScope(role=RoleCode.ADVISOR, user_id=10, all_customers=False, customer_ids=(3, 7))
ADVISOR_B = RowScope(role=RoleCode.ADVISOR, user_id=11, all_customers=False, customer_ids=(3, 7))
VIEWS = views_for_role(RoleCode.ADMIN)
CROSS_150 = "SELECT a.product_id, b.product_id FROM v_product a CROSS JOIN v_product b ORDER BY a.product_id, b.product_id LIMIT 150"


def limited(sql: str) -> str:
    return to_sql(enforce_row_limit(check_sql(sql, VIEWS)))


# ---------------------------------------------------------------------------
# 限行：AST 上合并 LIMIT
# ---------------------------------------------------------------------------
def test_limit_is_added_or_merged_without_conflict():
    assert limited("SELECT * FROM v_product") == "SELECT * FROM v_product LIMIT 101"
    assert limited("SELECT * FROM v_product LIMIT 20") == "SELECT * FROM v_product LIMIT 20"
    assert limited("SELECT * FROM v_product LIMIT 101") == "SELECT * FROM v_product LIMIT 101"
    assert limited("SELECT * FROM v_product LIMIT 500") == "SELECT * FROM v_product LIMIT 101"
    assert limited("SELECT * FROM v_product LIMIT 10, 200") == "SELECT * FROM v_product LIMIT 101 OFFSET 10"
    assert limited("SELECT * FROM v_product LIMIT 5 OFFSET 3") == "SELECT * FROM v_product LIMIT 5 OFFSET 3"
    assert limited("SELECT product_id FROM v_product UNION SELECT product_id FROM v_holdings LIMIT 1000") == (
        "SELECT product_id FROM v_product UNION SELECT product_id FROM v_holdings LIMIT 101"
    )


def test_inner_limits_are_kept_and_outer_limit_added():
    out = limited("SELECT * FROM (SELECT * FROM v_product LIMIT 500) t")
    assert out == "SELECT * FROM (SELECT * FROM v_product LIMIT 500) AS t LIMIT 101"


def test_non_literal_limit_is_rejected():
    with pytest.raises(SqlRejectedError):
        prepare_sql("SELECT * FROM v_product LIMIT (SELECT 1)", RISK)


def test_to_jsonable_normalises_db_types():
    from datetime import date, datetime
    from decimal import Decimal

    assert to_jsonable(Decimal("12")) == 12
    assert to_jsonable(Decimal("12.50")) == "12.50"  # 金额按字符串原样，保留末尾 0
    assert to_jsonable(Decimal("0.3333")) == "0.3333"
    assert to_jsonable(Decimal("1E+2")) == 100
    assert to_jsonable(date(2026, 12, 5)) == "2026-12-05"
    assert to_jsonable(datetime(2026, 12, 5, 9, 30)) == "2026-12-05 09:30:00"
    assert to_jsonable(None) is None


# ---------------------------------------------------------------------------
# 真实只读库
# ---------------------------------------------------------------------------
async def _product_count() -> int:
    async with get_ro_engine().connect() as conn:
        return int((await conn.execute(text("SELECT COUNT(*) FROM v_product"))).scalar_one())


@pytest.mark.db
async def test_150_rows_return_100_and_truncated():
    if await _product_count() < 13:  # 13 × 13 = 169 ≥ 150
        pytest.skip("产品种子数据不足 13 条")
    result = await execute_prepared(prepare_sql(CROSS_150, RISK), RISK, use_cache=False)
    assert len(result.rows) == MAX_ROWS == 100
    assert result.total_rows == 100
    assert result.truncated is True
    assert result.columns == ["product_id", "product_id"]  # 重名列不报 1060（没有外包派生表）


@pytest.mark.db
async def test_sql_with_own_limit_20_returns_20_rows():
    if await _product_count() < 5:
        pytest.skip("产品种子数据不足")
    sql = CROSS_150.replace("LIMIT 150", "LIMIT 20")
    result = await execute_prepared(prepare_sql(sql, RISK), RISK, use_cache=False)
    assert len(result.rows) == 20 and result.truncated is False


@pytest.mark.db
async def test_exactly_100_rows_is_not_truncated():
    if await _product_count() < 10:
        pytest.skip("产品种子数据不足")
    sql = CROSS_150.replace("LIMIT 150", "LIMIT 100")
    result = await execute_prepared(prepare_sql(sql, RISK), RISK, use_cache=False)
    assert len(result.rows) == 100 and result.truncated is False


@pytest.mark.db
async def test_like_percent_and_order_by_survive():
    result = await execute_prepared(
        prepare_sql("SELECT product_name FROM v_product WHERE product_name LIKE '%债券%' ORDER BY product_name DESC", RISK),
        RISK,
        use_cache=False,
    )
    names = [r[0] for r in result.rows]
    assert all("债券" in n for n in names)
    assert names == sorted(names, reverse=True)


@pytest.mark.db
async def test_unknown_column_raises_execution_error():
    with pytest.raises(QueryExecutionError) as info:
        await execute_prepared(prepare_sql("SELECT no_such_column FROM v_product", RISK), RISK, use_cache=False)
    assert "no_such_column" in str(info.value)


@pytest.mark.db
async def test_slow_query_is_stopped_by_max_execution_time(monkeypatch):
    if await _product_count() < 20:
        pytest.skip("产品种子数据不足，造不出慢查询")
    sql = (
        "SELECT COUNT(*) FROM v_product a, v_product b, v_product c, v_product d, v_product e "
        "WHERE a.nav + b.nav + c.nav + d.nav + e.nav > 0"
    )
    with pytest.raises(QueryTimeoutError):
        await execute_prepared(prepare_sql(sql, RISK), RISK, use_cache=False)


@pytest.mark.db
async def test_executor_uses_read_only_account():
    async with get_ro_engine().connect() as conn:
        user = (await conn.execute(text("SELECT CURRENT_USER()"))).scalar_one()
        grants = [r[0] for r in (await conn.execute(text("SHOW GRANTS"))).all()]
        limit_ms = (await conn.execute(text("SELECT @@session.max_execution_time"))).scalar_one()
    assert user.startswith("nl2sql_ro@")
    assert all("INSERT" not in g and "UPDATE" not in g and "DELETE" not in g and "ALL PRIVILEGES" not in g for g in grants)
    assert any("SELECT ON `wealth_ro`.*" in g for g in grants)
    assert limit_ms == get_settings().NL2SQL_MAX_EXECUTION_MS


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------
def test_cache_key_isolates_role_user_scope_sql_and_snapshot():
    sql = "SELECT * FROM v_product LIMIT 101"
    base = cache.cache_key(sql, RISK, "s1")
    assert base == cache.cache_key(sql, RISK, "s1")
    assert base.startswith("nl2sql:result:")
    others = {
        cache.cache_key(sql, ADMIN, "s1"),  # 换角色
        cache.cache_key(sql, RowScope(role=RoleCode.RISK_OFFICER, user_id=31, all_customers=True), "s1"),  # 同角色换人
        cache.cache_key(sql, ADVISOR, "s1"),
        cache.cache_key(sql, ADVISOR_B, "s1"),  # 同样的客户范围、不同顾问
        cache.cache_key(sql, RISK, "s2"),  # 数据时点变了
        cache.cache_key(sql.replace("101", "20"), RISK, "s1"),  # 查询定义变了
    }
    assert base not in others and len(others) == 6


@pytest.mark.db
async def test_repeat_query_hits_cache_and_other_role_or_user_misses(nl2sql_redis):
    sql = "SELECT product_type, COUNT(*) AS cnt FROM v_product GROUP BY product_type ORDER BY cnt DESC"
    first = await execute_prepared(prepare_sql(sql, RISK), RISK)
    second = await execute_prepared(prepare_sql(sql.lower(), RISK), RISK)  # 大小写不同，规范化后同一个键
    assert first.cached is False and second.cached is True
    assert second.rows == first.rows and second.columns == first.columns
    other_role = await execute_prepared(prepare_sql(sql, ADMIN), ADMIN)
    assert other_role.cached is False
    other_user = RowScope(role=RoleCode.RISK_OFFICER, user_id=RISK.user_id + 1, all_customers=True)
    assert (await execute_prepared(prepare_sql(sql, other_user), other_user)).cached is False
    keys = [k async for k in nl2sql_redis.scan_iter(match="nl2sql:result:*")]
    assert len(keys) == 3
    assert 0 < await nl2sql_redis.ttl(keys[0]) <= cache.CACHE_TTL_SECONDS


@pytest.mark.db
async def test_snapshot_changes_cache_key(monkeypatch):
    sql = "SELECT COUNT(*) AS n FROM v_product"
    await execute_prepared(prepare_sql(sql, RISK), RISK)
    assert (await execute_prepared(prepare_sql(sql, RISK), RISK)).cached is True

    async def _changed(conn, views):
        return "data-changed"

    monkeypatch.setattr(cache, "data_snapshot", _changed)
    assert (await execute_prepared(prepare_sql(sql, RISK), RISK)).cached is False


@pytest.mark.db
async def test_redis_failure_does_not_break_query(monkeypatch):
    class _Broken:
        async def get(self, *a, **k):
            raise RedisError("down")

        async def set(self, *a, **k):
            raise RedisError("down")

    monkeypatch.setattr(cache, "get_redis", lambda: _Broken())
    result = await execute_prepared(prepare_sql("SELECT COUNT(*) AS n FROM v_product", RISK), RISK)
    assert result.cached is False and result.rows
