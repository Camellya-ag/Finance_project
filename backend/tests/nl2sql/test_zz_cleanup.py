"""收尾检查：数据分析测试的写库都已回滚，Redis 键已清理（排在本目录最后执行）。"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.database import get_engine, get_redis

pytestmark = pytest.mark.db


async def test_no_archive_rows_were_committed_by_nl2sql_tests():
    async with get_engine().connect() as conn:
        sql = "SELECT COUNT(*) FROM conversation_archive WHERE session_id LIKE 'nl2sql-%'"
        n = (await conn.execute(text(sql))).scalar()
    assert n == 0


async def test_no_nl2sql_keys_left_in_test_redis():
    r = get_redis()
    leftovers = [k async for k in r.scan_iter(match="nl2sql:result:*")]
    leftovers += [k async for k in r.scan_iter(match="session:nl2sql-*")]
    assert leftovers == []
