"""收尾检查：前面所有对话测试的写库都已回滚，Redis 键已清理（排在最后执行）。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.database import get_engine, get_redis

pytestmark = pytest.mark.db


async def test_no_archive_rows_were_committed_by_chat_tests():
    # 用一条独立连接看已提交的数据：测试里的归档都在回滚的事务里，这里应该一行都看不到
    async with get_engine().connect() as conn:
        n = (await conn.execute(text("SELECT COUNT(*) FROM conversation_archive WHERE session_id LIKE 'chat-%'"))).scalar()
    assert n == 0


async def test_no_session_or_stream_keys_left_in_test_redis():
    r = get_redis()
    leftovers = [k async for k in r.scan_iter(match="session:chat-*")] + [k async for k in r.scan_iter(match="stream:*")]
    assert leftovers == []
