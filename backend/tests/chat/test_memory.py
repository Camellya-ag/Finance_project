"""短期记忆：token 预算、TTL 规则、会话归属、归档行（FR-106、FR-702、FR-808）。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from app.ai.memory.short_term import (
    ShortTermMemory,
    compute_ttl,
    count_tokens,
    messages_key,
    meta_key,
    trim_to_budget,
    write_archive_row,
)
from app.core.database import get_redis
from app.core.exceptions import ForbiddenError
from app.model.entities import ConversationArchive
from tests.chat.conftest import new_sid

pytestmark = pytest.mark.db


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


# -- token 预算 ---------------------------------------------------------------
def test_trim_keeps_newest_turns_and_drops_oldest():
    text = "债券基金的风险等级与起投金额说明。" * 6
    cost = count_tokens(text)
    msgs = []
    for turn in range(1, 11):
        msgs.append({"role": "user", "content": text, "turn_no": turn})
        msgs.append({"role": "assistant", "content": text, "turn_no": turn})
    kept = trim_to_budget(msgs, budget=cost * 2 * 3 + 5)  # 够放 3 个整轮
    assert [m["turn_no"] for m in kept] == [8, 8, 9, 9, 10, 10]
    assert [m["role"] for m in kept] == ["user", "assistant"] * 3  # 整轮保留、时间正序


def test_trim_all_fits_and_empty():
    assert trim_to_budget([], 100) == []
    msgs = [{"role": "user", "content": "你好", "turn_no": 1}]
    assert trim_to_budget(msgs, 4096) == msgs


async def test_recall_applies_budget_from_settings_value(chat_redis):
    sid = new_sid()
    mem = ShortTermMemory(token_budget=200)
    owner_meta_key = meta_key(sid)
    await chat_redis.hset(owner_meta_key, mapping={"owner": "1", "created_at": str(time.time()), "turn_no": "0"})
    big = "收益与风险说明，" * 4
    for turn in range(1, 8):
        await mem.append(sid, "user", f"问题{turn}{big}", turn_no=turn)
        await mem.append(sid, "assistant", f"回答{turn}{big}", turn_no=turn)
    recalled = await mem.recall(sid)
    turns = sorted({m["turn_no"] for m in recalled})
    assert turns and turns[-1] == 7 and 1 not in turns
    assert sum(count_tokens(m["content"]) for m in recalled) <= 200


# -- TTL ---------------------------------------------------------------------
def test_compute_ttl_is_min_of_idle_and_remaining():
    assert compute_ttl(0, 0, 1800, 86400) == 1800
    assert compute_ttl(0, 86400 - 600, 1800, 86400) == 600  # 临近 24 小时：取剩余时间
    assert compute_ttl(0, 86400, 1800, 86400) == 0  # 满 24 小时
    assert compute_ttl(0, 86400 + 5, 1800, 86400) < 0


async def test_every_access_resets_idle_ttl_and_caps_at_24h(db_session, chat_redis):
    clock = Clock()
    mem = ShortTermMemory(clock=clock)
    sid = new_sid()
    await mem.ensure_session(sid, 1, db_session)
    await mem.append(sid, "user", "你好", turn_no=1)
    assert 1790 <= await chat_redis.ttl(meta_key(sid)) <= 1800
    assert 1790 <= await chat_redis.ttl(messages_key(sid)) <= 1800

    clock.t += 3600  # 1 小时后再访问：续期回 30 分钟
    await mem.recall(sid)
    assert 1790 <= await chat_redis.ttl(messages_key(sid)) <= 1800

    clock.t = 1_000_000.0 + 86400 - 300  # 距创建满 24 小时只剩 5 分钟
    await mem.recall(sid)
    ttl = await chat_redis.ttl(messages_key(sid))
    assert 290 <= ttl <= 300
    assert 290 <= await chat_redis.ttl(meta_key(sid)) <= 300

    clock.t = 1_000_000.0 + 86400  # 满 24 小时：键被删除
    assert await mem.touch(sid) == 0
    assert await chat_redis.exists(meta_key(sid), messages_key(sid)) == 0


# -- 会话归属 ----------------------------------------------------------------
async def test_first_use_binds_owner_and_others_are_forbidden(db_session, chat_redis):
    mem = ShortTermMemory()
    sid = new_sid()
    meta = await mem.ensure_session(sid, 101, db_session)
    assert meta.owner == 101 and meta.turn_no == 0
    await mem.ensure_session(sid, 101, db_session)  # 本人再次使用没问题
    with pytest.raises(ForbiddenError):
        await mem.ensure_session(sid, 202, db_session)
    assert await chat_redis.hget(meta_key(sid), "owner") == "101"


async def test_ownership_survives_redis_expiry_via_archive(db_session, world, chat_redis):
    mem = ShortTermMemory()
    sid = new_sid()
    uid = world.users["cust1"].id
    await mem.ensure_session(sid, uid, db_session)
    await write_archive_row(
        db_session, session_id=sid, turn_no=1, role="user", user_id=uid, agent_type="客服", content="你好"
    )
    await chat_redis.delete(meta_key(sid), messages_key(sid))  # 模拟 Redis 键过期
    with pytest.raises(ForbiddenError):
        await mem.ensure_session(sid, world.users["cust2"].id, db_session)
    meta = await mem.ensure_session(sid, uid, db_session)
    assert meta.owner == uid
    assert meta.turn_no == 1  # 轮次号接着归档里的最大值，不会与已有归档行冲突
    assert await mem.next_turn(sid) == 2


async def test_next_turn_is_monotonic(db_session, chat_redis):
    mem = ShortTermMemory()
    sid = new_sid()
    await mem.ensure_session(sid, 1, db_session)
    assert [await mem.next_turn(sid) for _ in range(3)] == [1, 2, 3]


# -- 归档 --------------------------------------------------------------------
async def test_archive_masks_content_and_tool_calls_and_ignores_duplicates(db_session, world):
    uid = world.users["cust1"].id
    sid = new_sid()
    ok = await write_archive_row(
        db_session,
        session_id=sid,
        turn_no=1,
        role="user",
        user_id=uid,
        agent_type="客服",
        content="我的手机13812345678，卡号6222021234567890123",
        tool_calls=[{"tool": "rag_search", "note": "13812345678"}],
        trace_id="t-1",
    )
    assert ok
    dup = await write_archive_row(
        db_session, session_id=sid, turn_no=1, role="user", user_id=uid, agent_type="客服", content="重复"
    )
    assert dup is False  # 唯一键挡住重复写入
    rows = (await db_session.scalars(select(ConversationArchive).where(ConversationArchive.session_id == sid))).all()
    assert len(rows) == 1
    assert "13812345678" not in rows[0].content and "138****5678" in rows[0].content
    assert "6222021234567890123" not in rows[0].content
    assert rows[0].tool_calls == [{"tool": "rag_search", "note": "138****5678"}]


async def test_redis_is_the_test_db():
    # 夹具把 REDIS_URL 指到 15 号库，确认这组测试没有碰 0 号库
    assert get_redis().connection_pool.connection_kwargs.get("db") == 15
