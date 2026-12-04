"""MySQL ai_chat_sessions 数据访问。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.short_term.models_chat import AiChatSession


class ChatSessionRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_by_user(self, user_id: int) -> list[AiChatSession]:
        stmt = (
            select(AiChatSession)
            .where(AiChatSession.user_id == user_id, AiChatSession.is_deleted == 1)
            .order_by(AiChatSession.updated_at.desc())
        )
        result = await self.db.scalars(stmt)
        return list(result.all())

    async def get(self, user_id: int, session_id: str) -> AiChatSession | None:
        stmt = select(AiChatSession).where(
            AiChatSession.id == session_id,
            AiChatSession.user_id == user_id,
            AiChatSession.is_deleted == 1,
        )
        return await self.db.scalar(stmt)

    async def insert(self, row: AiChatSession) -> AiChatSession:
        self.db.add(row)
        await self.db.flush()
        return row

    async def save(self, row: AiChatSession) -> AiChatSession:
        await self.db.flush()
        return row
