"""业务操作 Agent 测试的公共夹具。全部写库在回滚的事务里；Redis 只用 15 号库。

- 假 LLM（ToolTransport）：按脚本返回工具调用，不联网；记录每次收到的消息（已经过占位符脱敏），
  用来断言送 LLM 的内容里没有真实姓名、手机号。参数里写 CUST 表示"填消息里出现的第一个客户占位符"，
  模拟真实 LLM 把 <CUST_n> 原样填进参数。
- ready：沿用 tests/operation 的造数（两位客户画像 C3、风评有效；R2 在售产品、R5 产品；系统账号），
  另造两位同名客户（都在顾问 1、经理 1 名下）和两款名称相近的产品。
- 事件发布换成记录器（OrderService 与工单服务各有一个入口）。
- 每个测试前后清掉 15 号库里本组的 session:opr-*、confirm:* 键；能力上限登记表每个测试换成空字典。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.ai.agents.base import AgentReply, AgentRequest
from app.ai.agents.operator import OperatorAgent
from app.ai.llm.client import LLMClient, LLMResult, Provider, set_llm_client
from app.ai.memory.short_term import get_short_term_memory, set_short_term_memory
from app.core.database import get_redis
from app.core.security import policy as policy_mod
from app.model.entities import FinCustomerProfile, FinProduct, SysUser, SysUserRole
from app.service import events as event_bus
from app.service import workorder as workorder_mod
from app.service.suitability import today_bj
from tests.conftest import _TEST_HASH
from tests.operation.conftest import EventLog, Ready, _make_ready, uid
from tests.suitability.conftest import years_ago

pytestmark = pytest.mark.db

CUST = object()  # 参数占位：换成消息里出现的第一个 <CUST_n>
PHONE = object()  # 同上，<PHONE_n 尾号xxxx>
CARD = object()  # 同上，<CARD_n>
_SENTINEL_RE = {
    id(CUST): re.compile(r"<CUST_\d+>"),
    id(PHONE): re.compile(r"<PHONE_\d+(?: 尾号\d{4})?>"),
    id(CARD): re.compile(r"<CARD_\d+>"),
}


def new_sid() -> str:
    return f"opr-{uuid.uuid4().hex[:16]}"


# ---------------------------------------------------------------------------
# 假 LLM：Function Calling
# ---------------------------------------------------------------------------
@dataclass
class Rule:
    keyword: str
    tool: str | None  # None：不调用工具
    args: dict[str, Any]


class ToolTransport:
    def __init__(self) -> None:
        self.rules: list[Rule] = []
        self.calls: list[list[dict[str, Any]]] = []  # 每次调用收到的消息（已脱敏）
        self.tools_seen: list[list[dict[str, Any]]] = []
        self.fail: bool = False

    def on(self, match: str, tool: str | None, /, **args: Any) -> None:
        """最后一条用户消息含 match 时调用 tool。后登记的优先。"""
        self.rules.insert(0, Rule(match, tool, args))

    def _resolve(self, value: Any, messages: list[dict[str, Any]]) -> Any:
        pattern = _SENTINEL_RE.get(id(value))
        if pattern is None:
            return value
        last = messages[-1]["content"]
        m = pattern.search(last) or pattern.search(" ".join(str(x.get("content", "")) for x in messages))
        return m.group(0) if m else None

    async def chat(self, *, model, messages, temperature, request_timeout, json_mode=False, tools=None, **kw) -> LLMResult:
        self.calls.append(messages)
        self.tools_seen.append(tools or [])
        if self.fail:
            from app.ai.llm.client import LLMPermanentError

            raise LLMPermanentError("down")
        last = messages[-1]["content"]
        for rule in self.rules:
            if rule.keyword in last:
                if rule.tool is None:
                    return LLMResult(content="请说明要办理的业务。")
                args = {k: self._resolve(v, messages) for k, v in rule.args.items()}
                args = {k: v for k, v in args.items() if v is not None}
                return LLMResult(content="", tool_calls=[{"id": "call_1", "name": rule.tool, "arguments": json.dumps(args, ensure_ascii=False)}])
        return LLMResult(content="请说明要办理的业务。")

    async def stream(self, **kw):  # pragma: no cover - 业务操作不走流式生成
        raise AssertionError("业务操作 Agent 不应调用流式生成")
        yield ""


@pytest.fixture
def llm() -> ToolTransport:
    t = ToolTransport()
    client = LLMClient([Provider("main", "main-model", t, max_attempts=1)], retry_delays=())
    set_llm_client(client)
    yield t
    set_llm_client(None)


# ---------------------------------------------------------------------------
# 环境隔离
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _isolated_capabilities(monkeypatch):
    monkeypatch.setattr(policy_mod, "AGENT_CAPABILITIES", {})


async def _clear_redis() -> None:
    r = get_redis()
    keys = [k async for k in r.scan_iter(match="session:opr-*")]
    keys += [k async for k in r.scan_iter(match="confirm:*")]
    if keys:
        await r.delete(*keys)


@pytest.fixture(autouse=True)
async def _clean_keys():
    await _clear_redis()
    yield
    await _clear_redis()
    set_short_term_memory(None)


@pytest.fixture(autouse=True)
def events(monkeypatch) -> EventLog:
    log = EventLog()

    async def _record(event_type, source_agent, payload):
        event_bus.build_envelope(event_type, source_agent, payload)
        log.items.append((event_type, source_agent, payload))
        return True

    monkeypatch.setattr(event_bus, "publish_event", _record)
    monkeypatch.setattr(workorder_mod, "publish_event", _record)
    return log


# ---------------------------------------------------------------------------
# 造数
# ---------------------------------------------------------------------------
@dataclass
class OpWorld:
    ready: Ready
    twin_name: str  # 两位同名客户的姓名
    twins: tuple[SysUser, SysUser]
    similar: tuple[FinProduct, FinProduct]  # 名称相近的两款产品
    similar_stem: str

    @property
    def db(self):
        return self.ready.db

    def p(self, key: str):
        return self.ready.p(key)

    def cid(self, key: str) -> int:
        return self.ready.cid(key)

    @property
    def product(self) -> FinProduct:
        return self.ready.product


async def _add_customer(db, world, key: str, real_name: str, phone: str, advisor: str, manager: str) -> SysUser:
    user = SysUser(
        username=f"t_{key}",
        password_hash=_TEST_HASH,
        user_type="CUSTOMER",
        customer_level="普通",
        real_name=real_name,
        phone=phone,
        birth_date=years_ago(40),
    )
    db.add(user)
    await db.flush()
    db.add(SysUserRole(user_id=user.id, role_id=world.roles["customer"].id))
    db.add(
        FinCustomerProfile(
            customer_id=user.id,
            advisor_id=world.users[advisor].id,
            manager_id=world.users[manager].id,
            risk_level="平衡型",
            risk_level_code="C3",
            assessment_valid_until=today_bj() + timedelta(days=200),
            annual_income=Decimal("200000"),
            total_assets=Decimal("800000"),
        )
    )
    await db.flush()
    world.users[key] = user
    return user


@pytest.fixture
async def ow(world, db_session, redis_clean) -> OpWorld:
    ready = await _make_ready(db_session, world)
    twin = f"欧阳{uid()[:4]}测"
    a = await _add_customer(db_session, world, "twin_a", twin, "13700001111", "advisor1", "manager1")
    b = await _add_customer(db_session, world, "twin_b", twin, "13900002222", "advisor1", "manager1")
    stem = f"同名测试{uid()[:4]}"
    p1 = FinProduct(product_code=f"S1{uid()}", product_name=f"{stem}债券A", product_type="债券基金", risk_level="R2", status="在售", min_amount=Decimal("1000"), nav=Decimal("1.100000"))
    p2 = FinProduct(product_code=f"S2{uid()}", product_name=f"{stem}债券C", product_type="债券基金", risk_level="R2", status="在售", min_amount=Decimal("1000"), nav=Decimal("1.200000"))
    db_session.add_all([p1, p2])
    await db_session.flush()
    await db_session.commit()
    return OpWorld(ready=ready, twin_name=twin, twins=(a, b), similar=(p1, p2), similar_stem=stem)


# ---------------------------------------------------------------------------
# 对话
# ---------------------------------------------------------------------------
@pytest.fixture
def chat(ow: OpWorld):
    """chat("advisor1", "帮张三申购……", sid=...) → AgentReply。每次新建 OperatorAgent（与线上每个请求一个实例一致）。"""

    async def _chat(user_key: str, message: str, *, sid: str, confirm_token: str | None = None, customer_id: int | None = None, agent: OperatorAgent | None = None) -> AgentReply:
        principal = ow.p(user_key)
        await get_short_term_memory().ensure_session(sid, principal.user_id, ow.db)
        req = AgentRequest(session_id=sid, message=message, principal=principal, customer_id=customer_id, confirm_token=confirm_token)
        return await (agent or OperatorAgent()).handle(req, ow.db)

    return _chat


async def txn_count(ow: OpWorld, customer_key: str) -> int:
    return len(await ow.ready.txns(customer_key))
