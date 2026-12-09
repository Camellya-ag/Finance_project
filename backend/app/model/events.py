"""事件总线的信封与 6 类载荷（API 接口设计第六节，OQ-09）。

- 频道 `event:{event_type}`；信封五个字段按需求 §6.5：event_type、source_agent、payload、timestamp、trace_id。
- 金额在载荷里也是字符串；载荷只放编号和级别，不放姓名、证件号等个人信息。
- event_key 用于消费去重（架构 4.6），由各载荷的 event_key() 给出。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

EventType = Literal[
    "risk_alert",
    "profile_update",
    "work_order_change",
    "knowledge_update",
    "large_transaction",
    "suspicious_intent",
]
SourceAgent = Literal["customer", "advisor", "risk", "analyst", "operator", "system"]


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def event_key(self) -> str:  # pragma: no cover - 子类实现
        raise NotImplementedError


class RiskAlertPayload(_Payload):
    alert_id: int
    alert_no: str
    customer_id: int
    alert_level: Literal["blue", "yellow", "red"]
    confidence: float
    rule_ids: list[str]
    alert_source: str
    transaction_ids: list[int]
    score: float | None = None  # 加权综合分（OQ-59），老消费者可忽略
    score_detail: dict[str, Any] | None = None

    def event_key(self) -> str:
        return str(self.alert_id)


class ProfileUpdatePayload(_Payload):
    customer_id: int
    updated_tags: list[str]
    risk_level_code: str | None
    profile_version: int

    def event_key(self) -> str:
        return f"{self.customer_id}:{self.profile_version}"


class WorkOrderChangePayload(_Payload):
    order_id: int
    work_order_no: str
    order_type: str
    customer_id: int
    old_status: str | None  # 新建工单时为 None
    new_status: str
    handler_id: int | None
    flow_seq: int  # 本次迁移在 flow_log 里的序号（从 1 开始），用于 event_key

    def event_key(self) -> str:
        return f"{self.order_id}:{self.new_status}:{self.flow_seq}"


class KnowledgeUpdatePayload(_Payload):
    knowledge_id: int
    doc_key: str
    knowledge_type: str
    action: Literal["add", "update", "delete"]
    version: str

    def event_key(self) -> str:
        return f"{self.knowledge_id}:{self.action}"


class LargeTransactionPayload(_Payload):
    transaction_id: int
    transaction_no: str
    customer_id: int
    transaction_type: str
    amount: str
    operator_id: int

    def event_key(self) -> str:
        return str(self.transaction_id)


class SuspiciousIntentPayload(_Payload):
    alert_id: int
    customer_id: int
    session_id: str
    topic: str
    count: int

    def event_key(self) -> str:
        return str(self.alert_id)


PAYLOAD_MODELS: dict[str, type[_Payload]] = {
    "risk_alert": RiskAlertPayload,
    "profile_update": ProfileUpdatePayload,
    "work_order_change": WorkOrderChangePayload,
    "knowledge_update": KnowledgeUpdatePayload,
    "large_transaction": LargeTransactionPayload,
    "suspicious_intent": SuspiciousIntentPayload,
}


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: EventType
    source_agent: SourceAgent
    payload: dict
    timestamp: str  # ISO 8601，+08:00
    trace_id: str | None = None
