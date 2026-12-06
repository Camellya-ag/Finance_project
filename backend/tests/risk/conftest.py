"""风控测试的公共夹具。规则、分级测试不连库；引擎、接口测试的写入都在回滚的事务里，Redis 只用 15 号库。

- ready / events / headers：沿用业务操作测试的夹具（两位 C3 客户、R2 产品、系统账号；事件记录器；登录头）。
- pending_clean：测试前后删掉 15 号库的 risk:alert:pending。
- add_txn：直接插一条流水（默认业务操作来源、未监测、当前时间的转出）。
- make_alert：直接造一条预警（默认规则命中、未处理、未上报，关联的"可疑交易上报"工单一并造出）。
- risk_llm / chat_risk：风控 Agent 测试的脚本化假 LLM（JSON 模式）与对话助手。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest

from app.ai.agents.base import AgentReply, AgentRequest
from app.ai.agents.risk import RiskAgent
from app.ai.llm.client import LLMClient, LLMResult, Provider, set_llm_client
from app.ai.memory.short_term import get_short_term_memory, set_short_term_memory
from app.core.database import get_redis
from app.core.security import policy as policy_mod
from app.model.entities import BizWorkOrder, FinRiskAlert, FinTransaction
from app.service import events as event_bus
from app.service import workorder as workorder_mod
from app.service.risk_engine import PENDING_KEY, now_bj
from app.service.workorder_states import ALERT_TYPE, flow_entry, new_work_order_no
from tests.operation.conftest import events, headers, ready  # noqa: F401  复用夹具


@pytest.fixture
async def pending_clean():
    r = get_redis()
    await r.delete(PENDING_KEY)
    yield r
    await r.delete(PENDING_KEY)


@pytest.fixture
def add_txn(db_session, ready):  # noqa: F811
    async def _add(
        customer: str = "cust1",
        *,
        kind: str = "转出",
        amount: str | None = "1000",
        at: datetime | None = None,
        **kw,
    ) -> FinTransaction:
        if kind in ("转入", "转出"):
            fields = {"transaction_type": "转账", "direction": kind, "counterparty_account": "6222000011112222"}
            fields["status"] = "已确认"
        else:
            fields = {"transaction_type": kind, "product_id": ready.product.id, "status": "待确认"}
        fields.update(kw)
        txn = FinTransaction(
            transaction_no=f"TR{uuid.uuid4().hex[:20]}",
            customer_id=ready.cid(customer),
            amount=None if amount is None else Decimal(amount),
            fund_channel=fields.pop("fund_channel", "账户"),
            source=fields.pop("source", "业务操作"),
            trade_time=at or now_bj(),
            **fields,
        )
        db_session.add(txn)
        await db_session.flush()
        return txn

    return _add


# ---------------------------------------------------------------------------
# 预警工厂
# ---------------------------------------------------------------------------
@pytest.fixture
def make_alert(db_session, ready):  # noqa: F811
    """造一条预警。规则命中（默认）时同时造关联工单（待处理）；可疑意图按表设计 3.7 固定低级别、无工单。
    返回 (alert, order 或 None)。可传 status="已确认" 等覆盖初始状态（确认/排除时自动补三列）。"""

    async def _make(
        customer: str = "cust1",
        *,
        source: str = "规则命中",
        level_db: str = "中",
        status: str = "未处理",
        report_status: str = "未上报",
    ) -> tuple[FinRiskAlert, BizWorkOrder | None]:
        at = now_bj()
        confidence = {"低": Decimal("0.40"), "中": Decimal("0.65"), "高": Decimal("0.85")}[
            "低" if source == "可疑意图" else level_db
        ]
        alert = FinRiskAlert(
            alert_no=f"ALT{at:%Y%m%d%H%M%S}{uuid.uuid4().hex[:6]}",
            customer_id=ready.cid(customer),
            alert_source=source,
            alert_type="疑似洗钱",
            alert_level="低" if source == "可疑意图" else level_db,
            confidence=confidence,
            trigger_rules=[] if source == "可疑意图" else ["RW-011"],
            rule_version=None if source == "可疑意图" else "RW-2.1-cfg-test",
            trigger_detail=(
                None if source == "可疑意图" else json.dumps({"note": "待核查线索", "hits": []}, ensure_ascii=False)
            ),
            history_hits=[],
            transaction_ids=[],
            session_id="sess-test" if source == "可疑意图" else None,
            status=status,
            report_status=report_status,
        )
        if status in ("已确认", "已排除"):
            alert.handler_id = ready.world.users["risk"].id
            alert.handle_result = "测试处置结论"
            alert.handle_time = at
        db_session.add(alert)
        await db_session.flush()

        order = None
        if source == "规则命中":
            # 工单初始状态与预警状态保持一致：预警处理中 → 工单处理中；预警已确认/已排除 → 工单待审核
            order_status = {"未处理": "待处理", "处理中": "处理中"}.get(status, "待审核")
            entries = [flow_entry(None, "待处理", ready.system_user_id, "create", "风控监测生成：待核查线索", at=at)]
            if order_status != "待处理":
                entries.append(flow_entry("待处理", "处理中", ready.world.users["risk"].id, "assign", at=at))
            if order_status == "待审核":
                entries.append(flow_entry("处理中", "待审核", ready.world.users["risk"].id, "submit", at=at))
            order = BizWorkOrder(
                work_order_no=new_work_order_no(at),
                order_type=ALERT_TYPE,
                sub_type=alert.alert_type,
                customer_id=alert.customer_id,
                submitter_id=ready.system_user_id,
                handler_id=ready.world.users["risk"].id if order_status != "待处理" else None,
                current_node="复核" if order_status == "待审核" else "初审",
                priority="紧急",
                status=order_status,
                biz_content={"alert_no": alert.alert_no},
                flow_log=entries,
                alert_id=alert.id,
            )
            db_session.add(order)
            await db_session.flush()
        return alert, order

    return _make


# ---------------------------------------------------------------------------
# 风控 Agent 测试夹具
# ---------------------------------------------------------------------------
def new_risk_sid() -> str:
    return f"rsk-{uuid.uuid4().hex[:16]}"


class RiskJsonTransport:
    """JSON 模式的脚本化假 LLM：on(keyword, **payload)，最后一条用户消息含 keyword 时返回该 JSON。"""

    def __init__(self) -> None:
        self.scripts: list[tuple[str, dict[str, Any]]] = []
        self.calls: list[list[dict[str, Any]]] = []

    def on(self, match: str, /, **payload: Any) -> None:
        self.scripts.insert(0, (match, payload))

    async def chat(
        self, *, model, messages, temperature, request_timeout, json_mode=False, tools=None, **kw
    ) -> LLMResult:
        self.calls.append(messages)
        last = messages[-1]["content"]
        for match, payload in self.scripts:
            if match in last:
                return LLMResult(content=json.dumps(payload, ensure_ascii=False))
        return LLMResult(content=json.dumps({"intent": "其他", "confidence": 0.1}, ensure_ascii=False))

    async def stream(self, **kw):  # pragma: no cover - 风控回复不走 LLM 流式生成
        raise AssertionError("风控 Agent 不应调用流式生成")
        yield ""


@pytest.fixture
def risk_llm():
    t = RiskJsonTransport()
    client = LLMClient([Provider("main", "main-model", t, max_attempts=1)], retry_delays=())
    set_llm_client(client)
    yield t
    set_llm_client(None)


@pytest.fixture
def isolated_capabilities(monkeypatch):
    monkeypatch.setattr(policy_mod, "AGENT_CAPABILITIES", {})


@pytest.fixture
def agent_events(monkeypatch):
    """业务操作测试同款：发布换成记录器（alert 服务经 workorder_trace、工单服务两个入口都换掉）。"""
    from tests.operation.conftest import EventLog

    log = EventLog()

    async def _record(event_type, source_agent, payload):
        event_bus.build_envelope(event_type, source_agent, payload)
        log.items.append((event_type, source_agent, payload))
        return True

    monkeypatch.setattr(event_bus, "publish_event", _record)
    monkeypatch.setattr(workorder_mod, "publish_event", _record)
    return log


@pytest.fixture
async def clean_risk_keys():
    r = get_redis()

    async def _clear():
        keys = [k async for k in r.scan_iter(match="session:rsk-*")]
        if keys:
            await r.delete(*keys)

    await _clear()
    yield r
    await _clear()
    set_short_term_memory(None)


@pytest.fixture
def chat_risk(db_session, ready, risk_llm, isolated_capabilities, agent_events, clean_risk_keys):  # noqa: F811
    """chat_risk("risk", "查一下红色预警", sid=new_risk_sid()) → AgentReply。

    每次新建 RiskAgent（与线上每个请求一个实例一致）。"""

    async def _chat(user_key: str, message: str, *, sid: str, customer_id: int | None = None) -> AgentReply:
        principal = ready.p(user_key)
        await get_short_term_memory().ensure_session(sid, principal.user_id, db_session)
        req = AgentRequest(session_id=sid, message=message, principal=principal, customer_id=customer_id)
        return await RiskAgent().handle(req, db_session)

    return _chat
