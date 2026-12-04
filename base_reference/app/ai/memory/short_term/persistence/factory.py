"""按名称创建会话持久化策略。"""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.short_term.persistence.base import ChatPersistenceStrategy
from app.ai.memory.short_term.persistence.config import chat_json_root, chat_sqlite_path, resolve_chat_storage
from app.ai.memory.short_term.persistence.json_store import JsonChatPersistence
from app.ai.memory.short_term.persistence.mysql import MysqlChatPersistence
from app.ai.memory.short_term.persistence.sqlite import SqliteChatPersistence
from app.core.exceptions.errors import BusinessError


def build_chat_persistence(
    name: str | None,
    *,
    db: AsyncSession | None = None,
    json_root: Path | None = None,
    sqlite_path: Path | None = None,
) -> ChatPersistenceStrategy:
    selected = resolve_chat_storage(name)
    if selected == "localstorage":
        raise BusinessError("localstorage 由前端负责", status_code=501)
    if selected == "mysql":
        if db is None:
            raise BusinessError("MySQL 会话存储需要数据库会话", status_code=500)
        return MysqlChatPersistence(db)
    if selected == "sqlite":
        return SqliteChatPersistence(sqlite_path or chat_sqlite_path())
    if selected == "json":
        return JsonChatPersistence(json_root or chat_json_root())
    raise BusinessError("不支持的会话存储方式", status_code=422)
