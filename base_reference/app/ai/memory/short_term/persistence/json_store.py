"""JSON 文件会话持久化。"""

import asyncio
import json
import uuid
from datetime import datetime
from pathlib import Path

from app.ai.memory.short_term.persistence.base import ChatPersistenceStrategy
from app.ai.memory.short_term.persistence.config import chat_json_root
from app.ai.memory.short_term.persistence.mapping import file_detail_to_json, file_json_to_detail
from app.core.exceptions.errors import BusinessError
from app.core.database import beijing
from app.ai.agents.chat_agent.schemas import ChatSessionDetail, ChatSessionMessage, ChatSessionSummary
from app.ai.memory.short_term.chat_session_rules import DEFAULT_TITLE, messages_to_json

_user_locks: dict[int, asyncio.Lock] = {}


def _lock_for(user_id: int) -> asyncio.Lock:
    if user_id not in _user_locks:
        _user_locks[user_id] = asyncio.Lock()
    return _user_locks[user_id]


def _user_dir(root: Path, user_id: int) -> Path:
    return root / str(user_id)


def _index_path(user_dir: Path) -> Path:
    return user_dir / "index.json"


def _session_path(user_dir: Path, session_id: str) -> Path:
    return user_dir / f"{session_id}.json"


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _load_index(user_dir: Path) -> list[dict]:
    path = _index_path(user_dir)
    if not path.is_file():
        return []
    return json.loads(_read_text(path))


def _save_index(user_dir: Path, items: list[dict]) -> None:
    items.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
    _write_text(_index_path(user_dir), json.dumps(items, ensure_ascii=False, indent=2))


class JsonChatPersistence(ChatPersistenceStrategy):
    name = "json"

    def __init__(self, root: Path | None = None):
        self.root = root or chat_json_root()

    async def list_sessions(self, user_id: int) -> list[ChatSessionSummary]:
        async with _lock_for(user_id):
            user_dir = _user_dir(self.root, user_id)
            items = await asyncio.to_thread(_load_index, user_dir)
            result: list[ChatSessionSummary] = []
            for item in items:
                result.append(
                    ChatSessionSummary(
                        id=item["id"],
                        title=item.get("title") or DEFAULT_TITLE,
                        updated_at=datetime.fromisoformat(item["updated_at"]),
                        message_count=int(item.get("message_count") or 0),
                    )
                )
            return result

    async def create_session(self, user_id: int, *, model: str | None = None) -> ChatSessionDetail:
        async with _lock_for(user_id):
            session_id = str(uuid.uuid4())
            now = datetime.now(beijing)
            detail = ChatSessionDetail(
                id=session_id,
                title=DEFAULT_TITLE,
                updated_at=now,
                message_count=0,
                messages=[],
                model=model,
            )
            user_dir = _user_dir(self.root, user_id)

            def _persist() -> None:
                _write_text(_session_path(user_dir, session_id), file_detail_to_json(detail))
                items = _load_index(user_dir)
                items = [item for item in items if item.get("id") != session_id]
                items.insert(
                    0,
                    {
                        "id": session_id,
                        "title": detail.title,
                        "updated_at": now.isoformat(),
                        "message_count": 0,
                    },
                )
                _save_index(user_dir, items)

            await asyncio.to_thread(_persist)
            return detail

    async def get_session(self, user_id: int, session_id: str) -> ChatSessionDetail | None:
        async with _lock_for(user_id):
            path = _session_path(_user_dir(self.root, user_id), session_id)
            if not path.is_file():
                return None
            raw = await asyncio.to_thread(_read_text, path)
            return file_json_to_detail(raw)

    async def save_session(
        self,
        user_id: int,
        session_id: str,
        *,
        title: str,
        messages: list[ChatSessionMessage],
        model: str | None,
    ) -> ChatSessionDetail:
        async with _lock_for(user_id):
            user_dir = _user_dir(self.root, user_id)
            path = _session_path(user_dir, session_id)
            if not path.is_file():
                raise BusinessError("会话不存在", status_code=404)
            now = datetime.now(beijing)
            messages_to_json(messages)
            detail = ChatSessionDetail(
                id=session_id,
                title=title,
                updated_at=now,
                message_count=len(messages),
                messages=messages,
                model=model,
            )

            def _persist() -> None:
                _write_text(path, file_detail_to_json(detail))
                items = _load_index(user_dir)
                found = False
                for item in items:
                    if item.get("id") == session_id:
                        item["title"] = title
                        item["updated_at"] = now.isoformat()
                        item["message_count"] = len(messages)
                        found = True
                        break
                if not found:
                    items.insert(
                        0,
                        {
                            "id": session_id,
                            "title": title,
                            "updated_at": now.isoformat(),
                            "message_count": len(messages),
                        },
                    )
                _save_index(user_dir, items)

            await asyncio.to_thread(_persist)
            return detail

    async def delete_session(self, user_id: int, session_id: str) -> bool:
        async with _lock_for(user_id):
            user_dir = _user_dir(self.root, user_id)
            path = _session_path(user_dir, session_id)
            if not path.is_file():
                return False

            def _remove() -> None:
                path.unlink(missing_ok=True)
                items = [item for item in _load_index(user_dir) if item.get("id") != session_id]
                _save_index(user_dir, items)

            await asyncio.to_thread(_remove)
            return True
