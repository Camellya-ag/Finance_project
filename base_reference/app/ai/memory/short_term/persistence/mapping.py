"""ORM / 文件记录与会话 DTO 互转。"""

import json
from datetime import datetime

from app.ai.agents.chat_agent.schemas import ChatSessionDetail, ChatSessionMessage, ChatSessionSummary
from app.ai.memory.short_term.chat_session_rules import messages_from_json


def row_to_detail(
    *,
    session_id: str,
    title: str,
    updated_at: datetime,
    messages_json: str,
    model: str | None,
) -> ChatSessionDetail:
    messages = messages_from_json(messages_json)
    return ChatSessionDetail(
        id=session_id,
        title=title,
        updated_at=updated_at,
        message_count=len(messages),
        messages=messages,
        model=model,
    )


def detail_to_summary(detail: ChatSessionDetail) -> ChatSessionSummary:
    return ChatSessionSummary(
        id=detail.id,
        title=detail.title,
        updated_at=detail.updated_at,
        message_count=detail.message_count,
    )


def file_detail_to_json(detail: ChatSessionDetail) -> str:
    payload = detail.model_dump(mode="json")
    return json.dumps(payload, ensure_ascii=False, indent=2)


def file_json_to_detail(raw: str) -> ChatSessionDetail:
    data = json.loads(raw)
    messages = [ChatSessionMessage.model_validate(item) for item in data.get("messages", [])]
    return ChatSessionDetail(
        id=data["id"],
        title=data.get("title") or "新对话",
        updated_at=datetime.fromisoformat(data["updated_at"]),
        message_count=len(messages),
        messages=messages,
        model=data.get("model"),
    )
