"""事件总线的发布端（架构 4.6，API 接口设计第六节）。消费端（订阅、去重、启动补偿）在 D7 补到本模块。

发布时机：业务事务提交之后再发布，事务回滚时不发。发布失败只记日志，不影响已提交的业务
（D7 的启动补偿会按库内数据补发，演示系统接受这一点）。
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from app.core.database import get_redis
from app.core.middleware.request_context import get_trace_id
from app.model.events import PAYLOAD_MODELS, EventEnvelope, EventType, SourceAgent

logger = logging.getLogger(__name__)
_TZ = ZoneInfo("Asia/Shanghai")


def channel(event_type: str) -> str:
    return f"event:{event_type}"


def build_envelope(event_type: EventType, source_agent: SourceAgent, payload: BaseModel) -> EventEnvelope:
    expected = PAYLOAD_MODELS[event_type]
    if not isinstance(payload, expected):
        raise TypeError(f"{event_type} 的载荷应为 {expected.__name__}，实际为 {type(payload).__name__}")
    return EventEnvelope(
        event_type=event_type,
        source_agent=source_agent,
        payload=payload.model_dump(mode="json"),
        timestamp=datetime.now(_TZ).isoformat(timespec="seconds"),
        trace_id=get_trace_id(),
    )


async def publish_event(event_type: EventType, source_agent: SourceAgent, payload: BaseModel) -> bool:
    """发布一条事件，返回是否成功发出。载荷类型与 event_type 不符时抛 TypeError（编程错误）。"""
    envelope = build_envelope(event_type, source_agent, payload)
    try:
        await get_redis().publish(channel(event_type), envelope.model_dump_json())
    except Exception:  # noqa: BLE001 - 发布失败不影响已提交的业务
        logger.warning("事件发布失败 event_type=%s key=%s", event_type, payload.event_key(), exc_info=True)
        return False
    return True
