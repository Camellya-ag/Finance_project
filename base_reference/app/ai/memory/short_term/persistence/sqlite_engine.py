"""独立 SQLite 引擎与会话表。"""

from datetime import datetime
from pathlib import Path

from sqlalchemy import DateTime, Integer, String, Text, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.ai.memory.short_term.persistence.config import chat_sqlite_path
from app.core.database import beijing

_engine = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_tables_ready_for: str | None = None


class ChatSqliteBase(DeclarativeBase):
    pass


class ChatSqliteSession(ChatSqliteBase):
    __tablename__ = "ai_chat_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="新对话")
    messages_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_deleted: Mapped[int] = mapped_column(Integer, default=1, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(beijing),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(beijing),
        onupdate=lambda: datetime.now(beijing),
        nullable=False,
    )


def _sqlite_url(path: Path) -> str:
    return f"sqlite+aiosqlite:///{path.resolve().as_posix()}"


async def get_sqlite_session_factory(path: Path | None = None) -> async_sessionmaker[AsyncSession]:
    global _engine, _session_factory, _tables_ready_for
    target = (path or chat_sqlite_path()).resolve()
    key = str(target)
    if _session_factory is None or _tables_ready_for != key:
        if _engine is not None:
            await _engine.dispose()
        target.parent.mkdir(parents=True, exist_ok=True)
        _engine = create_async_engine(_sqlite_url(target), echo=False)
        _session_factory = async_sessionmaker(bind=_engine, expire_on_commit=False)
        async with _engine.begin() as conn:
            await conn.run_sync(ChatSqliteBase.metadata.create_all)
        _tables_ready_for = key
    return _session_factory


async def dispose_sqlite_engine() -> None:
    global _engine, _session_factory, _tables_ready_for
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None
    _tables_ready_for = None
