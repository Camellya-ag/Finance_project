"""事件总线的发布端（架构 4.6，API 接口设计第六节）。消费端（订阅、去重、启动补偿）在 D7 补到本模块。

发布时机：业务事务提交之后再发布，事务回滚时不发。发布失败只记日志，不影响已提交的业务
（D7 的启动补偿会按库内数据补发，演示系统接受这一点）。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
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


_EVENT_TYPES = ("risk_alert", "suspicious_intent", "work_order_change", "large_transaction")


async def consume_event(envelope: EventEnvelope) -> bool:
    """处理事件，成功后标记；通知和标记在 Redis 中原子提交。"""
    from sqlalchemy import select

    from app.core.database import get_sessionmaker
    from app.core.mask import mask_name
    from app.model.entities import BizWorkOrder, FinCustomerProfile, SysUser
    from app.service.notifications import write_notifications
    from app.service.risk_engine import RiskEngine

    event_type = envelope.event_type
    if event_type not in _EVENT_TYPES:
        return False
    payload = PAYLOAD_MODELS[event_type].model_validate(envelope.payload)
    key = f"consumed:{event_type}:{payload.event_key()}"
    redis = get_redis()
    if await redis.exists(key):
        return False
    async with get_sessionmaker()() as db:
        if event_type == "large_transaction":
            await RiskEngine(db).monitor(payload.transaction_id)
            return bool(await redis.set(key, "1", nx=True, ex=8 * 86400))
        recipient_ids: set[int] = set()
        if event_type in ("risk_alert", "suspicious_intent"):
            ids = await db.scalars(select(SysUser.id).where(
                SysUser.user_type == "EMPLOYEE", SysUser.employee_role == "风控专员", SysUser.status == "正常"
            ))
            recipient_ids.update(ids.all())
        if event_type == "risk_alert":
            advisor = await db.scalar(select(FinCustomerProfile.advisor_id).where(
                FinCustomerProfile.customer_id == payload.customer_id
            ))
            if advisor:
                recipient_ids.add(advisor)
        elif event_type == "work_order_change":
            order = await db.get(BizWorkOrder, payload.order_id)
            if order is None:
                raise ValueError("工单不存在")
            recipient_ids.update(x for x in (order.handler_id, order.submitter_id) if x)
        name = await db.scalar(select(SysUser.real_name).where(SysUser.id == payload.customer_id))
        if name is None:
            raise ValueError("客户不存在")
        titles = {"risk_alert": "风控预警", "suspicious_intent": "可疑意图待核查", "work_order_change": "工单状态变化"}
        item = {
            "type": event_type,
            "title": titles[event_type],
            "customer": mask_name(name),
            "ref_id": payload.order_id if event_type == "work_order_change" else payload.alert_id,
            "create_time": envelope.timestamp,
        }
        return await write_notifications(key, recipient_ids, item)


async def compensate_alerts() -> None:
    """补偿最近七天未结案的预警，每条失败互不影响。"""
    from sqlalchemy import select

    from app.core.database import get_sessionmaker
    from app.model.entities import FinRiskAlert
    from app.model.enums import DB_TO_ALERT_LEVEL
    from app.model.events import RiskAlertPayload, SuspiciousIntentPayload

    async with get_sessionmaker()() as db:
        rows = (await db.scalars(select(FinRiskAlert).where(
            FinRiskAlert.create_time >= datetime.now(_TZ).replace(tzinfo=None) - timedelta(days=7),
            FinRiskAlert.status.in_(("未处理", "处理中")),
        ).order_by(FinRiskAlert.id))).all()
        for alert in rows:
            try:
                if alert.alert_source == "可疑意图":
                    kind = "suspicious_intent"
                    payload = SuspiciousIntentPayload(alert_id=alert.id, customer_id=alert.customer_id,
                                                      session_id=alert.session_id or "", topic="可疑意图", count=3)
                else:
                    kind = "risk_alert"
                    payload = RiskAlertPayload(alert_id=alert.id, alert_no=alert.alert_no,
                        customer_id=alert.customer_id, alert_level=DB_TO_ALERT_LEVEL[alert.alert_level],
                        confidence=float(alert.confidence), rule_ids=alert.trigger_rules or [],
                        alert_source=alert.alert_source, transaction_ids=alert.transaction_ids or [])
                envelope = build_envelope(kind, "system", payload)
                envelope.timestamp = alert.create_time.replace(tzinfo=_TZ).isoformat()
                await consume_event(envelope)
            except Exception:  # noqa: BLE001 - 单条失败留待下次补偿
                logger.exception("补偿预警失败 alert_id=%s", alert.id)


async def consume_forever() -> None:
    """断线重连后重新补偿；订阅后再补偿一次以覆盖扫描期间的新预警。"""
    from app.service.risk_engine import compensate_unmonitored

    try:
        await compensate_unmonitored()
    except Exception:  # noqa: BLE001 - 启动补偿失败不阻止订阅
        logger.exception("启动流水监测补偿失败")
    while True:
        try:
            await compensate_alerts()
            async with get_redis().pubsub() as pubsub:
                await pubsub.subscribe(*(channel(t) for t in _EVENT_TYPES))
                await compensate_alerts()
                async for message in pubsub.listen():
                    if message["type"] != "message":
                        continue
                    try:
                        await consume_event(EventEnvelope.model_validate_json(message["data"]))
                    except Exception:  # noqa: BLE001 - 不写完成标记，后续补偿可重试
                        logger.exception("消费事件失败")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - Redis 或数据库恢复后重新订阅
            logger.exception("事件订阅中断，将重试")
            await asyncio.sleep(5)
