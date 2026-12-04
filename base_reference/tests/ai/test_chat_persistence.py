#!/usr/bin/env python3
"""在 student_system-master 根目录执行：python scripts/test_chat_persistence.py"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.exceptions.errors import BusinessError
from app.ai.memory.short_term.persistence.factory import build_chat_persistence
from app.ai.agents.chat_agent.schemas import ChatSessionMessage


def test_factory_rejects_unknown():
    try:
        build_chat_persistence("redis")
        raise AssertionError("expected BusinessError")
    except BusinessError as exc:
        assert exc.status_code == 422


def test_factory_localstorage_is_501():
    try:
        build_chat_persistence("localstorage")
        raise AssertionError("expected BusinessError")
    except BusinessError as exc:
        assert exc.status_code == 501


async def test_json_strategy_crud():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        strategy = build_chat_persistence("json", json_root=root)
        created = await strategy.create_session(7, model="deepseek-chat")
        assert created.id
        assert created.message_count == 0
        listed = await strategy.list_sessions(7)
        assert len(listed) == 1
        messages = [
            ChatSessionMessage(role="user", content="你好"),
            ChatSessionMessage(role="assistant", content="你好！", reasoning="想一下", tool_call_flow=None),
        ]
        saved = await strategy.save_session(
            7,
            created.id,
            title="你好",
            messages=messages,
            model="deepseek-chat",
        )
        assert saved.message_count == 2
        assert saved.messages[1].reasoning == "想一下"
        loaded = await strategy.get_session(7, created.id)
        assert loaded is not None
        assert loaded.messages[0].content == "你好"
        assert await strategy.delete_session(7, created.id)
        assert await strategy.get_session(7, created.id) is None


async def test_sqlite_strategy_crud():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "chat.sqlite"
        strategy = build_chat_persistence("sqlite", sqlite_path=db_path)
        created = await strategy.create_session(3)
        saved = await strategy.save_session(
            3,
            created.id,
            title="测试",
            messages=[ChatSessionMessage(role="user", content="ping")],
            model=None,
        )
        assert saved.title == "测试"
        assert len(await strategy.list_sessions(3)) == 1
        assert await strategy.delete_session(3, created.id)
        assert not await strategy.list_sessions(3)
        from app.ai.memory.short_term.persistence.sqlite_engine import dispose_sqlite_engine

        await dispose_sqlite_engine()


def main():
    test_factory_rejects_unknown()
    test_factory_localstorage_is_501()
    asyncio.run(test_json_strategy_crud())
    asyncio.run(test_sqlite_strategy_crud())
    print("test_chat_persistence: ok")


class ChatPersistenceTests(unittest.IsolatedAsyncioTestCase):
    def test_factory_rejects_unknown(self) -> None:
        test_factory_rejects_unknown()

    def test_factory_localstorage_is_501(self) -> None:
        test_factory_localstorage_is_501()

    async def test_json_strategy_crud(self) -> None:
        await test_json_strategy_crud()

    async def test_sqlite_strategy_crud(self) -> None:
        await test_sqlite_strategy_crud()


if __name__ == "__main__":
    main()
