"""SQLite 文件会话持久化。"""

import uuid
from pathlib import Path

from sqlalchemy import select

from app.ai.memory.short_term.persistence.base import ChatPersistenceStrategy
from app.ai.memory.short_term.persistence.config import chat_sqlite_path
from app.ai.memory.short_term.persistence.mapping import row_to_detail
from app.ai.memory.short_term.persistence.sqlite_engine import ChatSqliteSession, get_sqlite_session_factory
from app.core.exceptions.errors import BusinessError
from app.ai.agents.chat_agent.schemas import ChatSessionDetail, ChatSessionMessage, ChatSessionSummary
from app.ai.memory.short_term.chat_session_rules import DEFAULT_TITLE, messages_to_json


class SqliteChatPersistence(ChatPersistenceStrategy):
    name = "sqlite"

    def __init__(self, path: Path | None = None):
        self.path = path or chat_sqlite_path()

    async def _factory(self):
        return await get_sqlite_session_factory(self.path)

    async def list_sessions(self, user_id: int) -> list[ChatSessionSummary]:
        factory = await self._factory()
        async with factory() as db:
            stmt = (
                select(ChatSqliteSession)
                .where(ChatSqliteSession.user_id == user_id, ChatSqliteSession.is_deleted == 1)
                .order_by(ChatSqliteSession.updated_at.desc())
            )
            rows = list((await db.scalars(stmt)).all())
        result: list[ChatSessionSummary] = []
        for row in rows:
            detail = row_to_detail(
                session_id=row.id,
                title=row.title,
                updated_at=row.updated_at,
                messages_json=row.messages_json,
                model=row.model,
            )
            result.append(
                ChatSessionSummary(
                    id=detail.id,
                    title=detail.title,
                    updated_at=detail.updated_at,
                    message_count=detail.message_count,
                )
            )
        return result

    async def create_session(self, user_id: int, *, model: str | None = None) -> ChatSessionDetail:
        session_id = str(uuid.uuid4())
        factory = await self._factory()
        async with factory() as db:
            row = ChatSqliteSession(
                id=session_id,
                user_id=user_id,
                title=DEFAULT_TITLE,
                messages_json="[]",
                model=model,
            )
            db.add(row)
            await db.commit()
            await db.refresh(row)
            return row_to_detail(
                session_id=row.id,
                title=row.title,
                updated_at=row.updated_at,
                messages_json=row.messages_json,
                model=row.model,
            )

    async def get_session(self, user_id: int, session_id: str) -> ChatSessionDetail | None:
        factory = await self._factory()
        async with factory() as db:
            stmt = select(ChatSqliteSession).where(
                ChatSqliteSession.id == session_id,
                ChatSqliteSession.user_id == user_id,
                ChatSqliteSession.is_deleted == 1,
            )
            row = await db.scalar(stmt)
            if row is None:
                return None
            return row_to_detail(
                session_id=row.id,
                title=row.title,
                updated_at=row.updated_at,
                messages_json=row.messages_json,
                model=row.model,
            )

    async def save_session(
        self,
        user_id: int,
        session_id: str,
        *,
        title: str,
        messages: list[ChatSessionMessage],
        model: str | None,
    ) -> ChatSessionDetail:
        factory = await self._factory()
        async with factory() as db:
            stmt = select(ChatSqliteSession).where(
                ChatSqliteSession.id == session_id,
                ChatSqliteSession.user_id == user_id,
                ChatSqliteSession.is_deleted == 1,
            )
            row = await db.scalar(stmt)
            if row is None:
                raise BusinessError("会话不存在", status_code=404)
            row.title = title
            row.messages_json = messages_to_json(messages)
            row.model = model
            await db.commit()
            await db.refresh(row)
            return row_to_detail(
                session_id=row.id,
                title=row.title,
                updated_at=row.updated_at,
                messages_json=row.messages_json,
                model=row.model,
            )

    async def delete_session(self, user_id: int, session_id: str) -> bool:
        factory = await self._factory()
        async with factory() as db:
            stmt = select(ChatSqliteSession).where(
                ChatSqliteSession.id == session_id,
                ChatSqliteSession.user_id == user_id,
                ChatSqliteSession.is_deleted == 1,
            )
            row = await db.scalar(stmt)
            if row is None:
                return False
            row.is_deleted = 0
            await db.commit()
            return True
