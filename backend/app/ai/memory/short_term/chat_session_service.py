"""DeepSeek 多会话持久化业务。"""

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.short_term.persistence.config import resolve_chat_storage
from app.ai.memory.short_term.persistence.factory import build_chat_persistence
from app.core.exceptions.errors import BusinessError
from app.core.database import get_db
from app.ai.agents.chat_agent.schemas import (
    ChatSessionCreateRequest,
    ChatSessionDetail,
    ChatSessionSaveRequest,
    ChatSessionSummary,
)
from app.ai.memory.short_term.chat_session_rules import derive_title, validate_messages


class ChatSessionService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.storage_kind = resolve_chat_storage()

    def _require_backend_storage(self) -> None:
        if self.storage_kind == "localstorage":
            raise BusinessError("会话存储由浏览器 localStorage 负责", status_code=501)

    def _strategy(self):
        return build_chat_persistence(self.storage_kind, db=self.db)

    async def list_sessions(self, user_id: int) -> list[ChatSessionSummary]:
        self._require_backend_storage()
        return await self._strategy().list_sessions(user_id)

    async def create_session(self, user_id: int, body: ChatSessionCreateRequest | None = None) -> ChatSessionDetail:
        self._require_backend_storage()
        model = body.model if body else None
        detail = await self._strategy().create_session(user_id, model=model)
        if self.storage_kind == "mysql":
            await self.db.commit()
        return detail

    async def get_session(self, user_id: int, session_id: str) -> ChatSessionDetail:
        self._require_backend_storage()
        detail = await self._strategy().get_session(user_id, session_id)
        if detail is None:
            raise BusinessError("会话不存在", status_code=404)
        return detail

    async def save_session(self, user_id: int, session_id: str, body: ChatSessionSaveRequest) -> ChatSessionDetail:
        self._require_backend_storage()
        validate_messages(body.messages)
        title = derive_title(body.messages, body.title)
        detail = await self._strategy().save_session(
            user_id,
            session_id,
            title=title,
            messages=body.messages,
            model=body.model,
        )
        if self.storage_kind == "mysql":
            await self.db.commit()
        return detail

    async def delete_session(self, user_id: int, session_id: str) -> None:
        self._require_backend_storage()
        deleted = await self._strategy().delete_session(user_id, session_id)
        if not deleted:
            raise BusinessError("会话不存在", status_code=404)
        if self.storage_kind == "mysql":
            await self.db.commit()


def chat_session_service(db: AsyncSession = Depends(get_db)) -> ChatSessionService:
    return ChatSessionService(db)
