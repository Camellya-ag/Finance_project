"""会话持久化策略接口。"""

from abc import ABC, abstractmethod

from app.ai.agents.chat_agent.schemas import ChatSessionDetail, ChatSessionMessage, ChatSessionSummary


class ChatPersistenceStrategy(ABC):
    """按 user_id 隔离的会话 CRUD。"""

    name: str

    @abstractmethod
    async def list_sessions(self, user_id: int) -> list[ChatSessionSummary]:
        """返回当前用户未删除会话摘要。"""

    @abstractmethod
    async def create_session(self, user_id: int, *, model: str | None = None) -> ChatSessionDetail:
        """创建空会话。"""

    @abstractmethod
    async def get_session(self, user_id: int, session_id: str) -> ChatSessionDetail | None:
        """按 id 读取；不存在或非本人则 None。"""

    @abstractmethod
    async def save_session(
        self,
        user_id: int,
        session_id: str,
        *,
        title: str,
        messages: list[ChatSessionMessage],
        model: str | None,
    ) -> ChatSessionDetail:
        """全量替换 messages 等字段。"""

    @abstractmethod
    async def delete_session(self, user_id: int, session_id: str) -> bool:
        """删除或软删；不存在返回 False。"""
