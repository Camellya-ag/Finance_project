"""记忆设置与会话登记数据访问。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.short_term.models_memory import AiChatMemorySession, AiMemorySessionRegistry, AiMemoryTask, AiUserMemorySettings
from app.ai.memory.defaults import DEFAULT_MEMORY_SETTINGS


class MemoryRepository:
    @staticmethod
    async def get_settings_row(db: AsyncSession, user_id: int) -> AiUserMemorySettings | None:
        result = await db.execute(select(AiUserMemorySettings).where(AiUserMemorySettings.user_id == user_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def get_settings(db: AsyncSession, user_id: int) -> tuple[dict, int]:
        row = await MemoryRepository.get_settings_row(db, user_id)
        if row is None:
            return dict(DEFAULT_MEMORY_SETTINGS), 0
        data = {
            "preset": row.preset,
            "context_mode": row.context_mode,
            "window_turns": row.window_turns,
            "max_context_tokens": row.max_context_tokens,
            "summary_max_chars": row.summary_max_chars,
            "long_term_enabled": row.long_term_enabled,
            "long_term_scope": row.long_term_scope,
        }
        return data, row.settings_version

    @staticmethod
    async def upsert_settings(db: AsyncSession, user_id: int, normalized: dict) -> tuple[dict, int]:
        row = await MemoryRepository.get_settings_row(db, user_id)
        if row is None:
            row = AiUserMemorySettings(user_id=user_id, settings_version=1, **normalized)
            db.add(row)
        else:
            for key, value in normalized.items():
                setattr(row, key, value)
            row.settings_version = row.settings_version + 1
        await db.flush()
        return normalized, row.settings_version

    @staticmethod
    async def get_session_registry(
        db: AsyncSession, user_id: int, session_id: str
    ) -> AiMemorySessionRegistry | None:
        result = await db.execute(
            select(AiMemorySessionRegistry).where(
                AiMemorySessionRegistry.id == session_id,
                AiMemorySessionRegistry.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_registry_by_id(db: AsyncSession, session_id: str) -> AiMemorySessionRegistry | None:
        return await db.get(AiMemorySessionRegistry, session_id)

    @staticmethod
    async def create_session_registry(db: AsyncSession, user_id: int, session_id: str) -> AiMemorySessionRegistry:
        row = AiMemorySessionRegistry(id=session_id, user_id=user_id, status="active", cleanup_status="idle")
        db.add(row)
        await db.flush()
        return row

    @staticmethod
    async def get_chat_memory_session(
        db: AsyncSession, user_id: int, session_id: str
    ) -> AiChatMemorySession | None:
        result = await db.execute(
            select(AiChatMemorySession).where(
                AiChatMemorySession.user_id == user_id,
                AiChatMemorySession.session_id == session_id,
            )
        )
        return result.scalar_one_or_none()


    @staticmethod
    async def latest_task(db: AsyncSession, user_id: int, session_id: str, kind: str):
        result = await db.execute(select(AiMemoryTask).where(
            AiMemoryTask.user_id == user_id, AiMemoryTask.session_id == session_id,
            AiMemoryTask.kind == kind).order_by(AiMemoryTask.updated_at.desc(), AiMemoryTask.id.desc()).limit(1))
        return result.scalar_one_or_none()

    @staticmethod
    async def get_task(db: AsyncSession, task_id: str):
        return await db.get(AiMemoryTask, task_id)

    @staticmethod
    def create_task(db: AsyncSession, task_id: str, user_id: int, session_id: str, kind: str):
        row = AiMemoryTask(id=task_id, user_id=user_id, session_id=session_id, kind=kind, state="pending")
        db.add(row)
        return row

    @staticmethod
    def create_chat_memory_session(db: AsyncSession, user_id: int, session_id: str):
        row = AiChatMemorySession(user_id=user_id, session_id=session_id)
        db.add(row)
        return row

    @staticmethod
    async def delete_chat_memory_session(db: AsyncSession, row: AiChatMemorySession):
        await db.delete(row)
