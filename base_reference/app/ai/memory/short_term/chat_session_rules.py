"""会话持久化校验与标题推导。"""

import json

from app.core.exceptions.errors import BusinessError
from app.ai.agents.chat_agent.schemas import ChatSessionMessage

MAX_CHAT_MESSAGES = 50
MAX_MESSAGE_CONTENT = 16000
MAX_MESSAGES_JSON_BYTES = 2 * 1024 * 1024
DEFAULT_TITLE = "新对话"
TITLE_MAX_LEN = 40


def derive_title(messages: list[ChatSessionMessage], explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()[:200]
    for item in messages:
        if item.role == "user" and item.content.strip():
            text = item.content.strip().replace("\n", " ")
            return text[:TITLE_MAX_LEN] if len(text) > TITLE_MAX_LEN else text
    return DEFAULT_TITLE


def validate_messages(messages: list[ChatSessionMessage]) -> None:
    if len(messages) > MAX_CHAT_MESSAGES:
        raise BusinessError(f"单会话消息不能超过 {MAX_CHAT_MESSAGES} 条", status_code=422)
    for item in messages:
        if len(item.content) > MAX_MESSAGE_CONTENT:
            raise BusinessError(f"单条消息不能超过 {MAX_MESSAGE_CONTENT} 个字符", status_code=422)


def messages_to_json(messages: list[ChatSessionMessage]) -> str:
    payload = [item.model_dump(mode="json") for item in messages]
    raw = json.dumps(payload, ensure_ascii=False)
    if len(raw.encode("utf-8")) > MAX_MESSAGES_JSON_BYTES:
        raise BusinessError("会话内容过大", status_code=413)
    return raw


def messages_from_json(raw: str) -> list[ChatSessionMessage]:
    data = json.loads(raw or "[]")
    return [ChatSessionMessage.model_validate(item) for item in data]
