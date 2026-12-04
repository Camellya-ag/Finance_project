"""MySQL 会话持久化。"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.short_term.persistence.base import ChatPersistenceStrategy
from app.ai.memory.short_term.persistence.mapping import row_to_detail
from app.ai.memory.short_term.chat_repository import ChatSessionRepository
from app.ai.memory.short_term.models_chat import AiChatSession
from app.ai.agents.chat_agent.schemas import ChatSessionDetail, ChatSessionMessage, ChatSessionSummary
from app.ai.memory.short_term.chat_session_rules import DEFAULT_TITLE, messages_to_json


class MysqlChatPersistence(ChatPersistenceStrategy):
    name = "mysql"

    def __init__(self, db: AsyncSession):
        self.dao = ChatSessionRepository(db)

    async def list_sessions(self, user_id: int) -> list[ChatSessionSummary]:
        rows = await self.dao.list_by_user(user_id)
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
        row = AiChatSession(
            id=session_id,
            user_id=user_id,
            title=DEFAULT_TITLE,
            messages_json="[]",
            model=model,
        )
        await self.dao.insert(row)
        return row_to_detail(
            session_id=row.id,
            title=row.title,
            updated_at=row.updated_at,
            messages_json=row.messages_json,
            model=row.model,
        )

    async def get_session(self, user_id: int, session_id: str) -> ChatSessionDetail | None:
        row = await self.dao.get(user_id, session_id)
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
        row = await self.dao.get(user_id, session_id)
        if row is None:
            from app.core.exceptions.errors import BusinessError

            raise BusinessError("会话不存在", status_code=404)
        row.title = title
        row.messages_json = messages_to_json(messages)
        row.model = model
        await self.dao.save(row)
        return row_to_detail(
            session_id=row.id,
            title=row.title,
            updated_at=row.updated_at,
            messages_json=row.messages_json,
            model=row.model,
        )

    async def delete_session(self, user_id: int, session_id: str) -> bool:
        row = await self.dao.get(user_id, session_id)
        if row is None:
            return False
        row.is_deleted = 0
        await self.dao.save(row)
        return True
