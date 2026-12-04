"""读取 CHAT_STORAGE 及相关路径。"""

import os
from pathlib import Path

from app.core.exceptions.errors import BusinessError

ALLOWED_CHAT_STORAGE = frozenset({"localstorage", "mysql", "sqlite", "json"})


def resolve_chat_storage(name: str | None = None) -> str:
    selected = name if name is not None else os.getenv("CHAT_STORAGE", "localstorage")
    selected = selected.strip().lower()
    if selected not in ALLOWED_CHAT_STORAGE:
        raise BusinessError("不支持的会话存储方式", status_code=422)
    return selected


def chat_json_root() -> Path:
    raw = os.getenv("CHAT_JSON_ROOT", "data/ai_chats")
    return Path(raw)


def chat_sqlite_path() -> Path:
    raw = os.getenv("CHAT_SQLITE_PATH", "data/chat_sessions.sqlite")
    return Path(raw)
