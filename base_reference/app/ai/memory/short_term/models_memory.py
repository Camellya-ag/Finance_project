"""AI 记忆相关表（设置、会话登记、滚动摘要）。"""

from datetime import datetime

from sqlalchemy import Boolean, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AiUserMemorySettings(Base):
    __tablename__ = "ai_user_memory_settings"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    preset: Mapped[str] = mapped_column(String(16), nullable=False, default="default")
    context_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="full")
    window_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    max_context_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=8000)
    summary_max_chars: Mapped[int] = mapped_column(Integer, nullable=False, default=2000)
    long_term_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    long_term_scope: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    settings_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class AiMemorySessionRegistry(Base):
    """记忆功能用的会话登记（localStorage 与后端模式均可用）。"""

    __tablename__ = "ai_memory_session_registry"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    cleanup_status: Mapped[str] = mapped_column(String(16), nullable=False, default="idle")


class AiChatMemorySession(Base):
    """summary_recent 模式的滚动摘要。"""

    __tablename__ = "ai_chat_memory_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    session_id: Mapped[str] = mapped_column(String(36), unique=True, index=True, nullable=False)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    covered_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prefix_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary_status: Mapped[str] = mapped_column(String(16), nullable=False, default="idle")
    summary_updated_at: Mapped[datetime | None] = mapped_column(nullable=True)


class AiMemoryTask(Base):
    """Small durable status records; source text is never retained here."""
    __tablename__ = "ai_memory_tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    session_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    message: Mapped[str | None] = mapped_column(String(256), nullable=True)

