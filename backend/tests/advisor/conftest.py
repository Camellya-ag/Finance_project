"""投顾（D5）测试的公共夹具。

- 假 LLM、假检索器沿用 tests/chat/conftest.py：按关键词脚本化意图分类，生成回答时记录送出的消息。不联网。
- seed：已提交的种子数据里的客户王建国（wangjianguo，C4，顾问李明哲）、陈秀兰（chenxiulan，C1，顾问周雨桐）和员工账号。
  OQ-50 删除 customer_a/customer_b 后，Seed 的 customer_a/b 字段改指这两位原始客户；
  customer_a 是 C4 钻石（李明哲名下）、customer_b 是 C1 普通（周雨桐名下）。
  数据没有导入时用到它的用例 skip 并说明。写库的用例都在 db_session 的回滚事务里。
- wjg_twin：临时第二位"王建国"（挂在李明哲名下），OQ-50 删除种子重名客户后，同名消歧用例改用它，
  在 db_session 的回滚事务里创建，不外泄。
- graph_client：真实 Neo4j（settings 里的连接），连不上时依赖它的用例 skip 并说明；
  broken_neo4j：指向没有服务的端口，用来测"Neo4j 不可用"的降级，不需要真实 Neo4j。
- Agent 能力上限登记表在每个测试里换成空字典，结束自动还原；Redis 用 15 号库，只清本组的 session:adv-*、stream:* 键。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import select

from app.ai.agents.advisor import AdvisorAgent
from app.ai.agents.base import AgentRequest
from app.ai.llm.client import set_llm_client
from app.ai.memory.short_term import get_short_term_memory, set_short_term_memory
from app.ai.rag.contract import set_retriever
from app.ai.tools.neo4j_tool import GraphUnavailableError, Neo4jClient, close_neo4j, get_neo4j
from app.core.database import get_redis
from app.core.security import policy as policy_mod
from app.core.security.principal import principal_from_user
from app.model.entities import SysUser
from app.service.graph_rag import reset_entity_cache
from tests.chat.conftest import FakeRetriever, LLMKit


def new_sid() -> str:
    return f"adv-{uuid.uuid4().hex[:16]}"


@pytest.fixture
def llm():
    kit = LLMKit()
    set_llm_client(kit.client)
    yield kit
    set_llm_client(None)


@pytest.fixture
def retriever():
    r = FakeRetriever()
    set_retriever(r)
    yield r
    set_retriever(None)


@pytest.fixture(autouse=True)
def _isolated_capabilities(monkeypatch):
    monkeypatch.setattr(policy_mod, "AGENT_CAPABILITIES", {})


@pytest.fixture(autouse=True)
def _fresh_entity_cache():
    reset_entity_cache()
    yield
    reset_entity_cache()


@pytest.fixture(autouse=True)
async def adv_redis():
    r = get_redis()

    async def _clear():
        keys = [k async for k in r.scan_iter(match="session:adv-*")]
        keys += [k async for k in r.scan_iter(match="stream:*")]
        if keys:
            await r.delete(*keys)

    await _clear()
    yield r
    await _clear()
    set_short_term_memory(None)


@pytest.fixture(scope="session")
async def graph_client():
    client = get_neo4j()
    try:
        await client.read("RETURN 1 AS ok")
    except GraphUnavailableError:
        await close_neo4j()
        pytest.skip("Neo4j 连不上（检查 .env 的 NEO4J_URI、NEO4J_PASSWORD 和 Docker 里的 neo4j 容器），跳过需要图谱的投顾测试")
    yield client
    await close_neo4j()


@pytest.fixture
async def broken_neo4j():
    client = Neo4jClient("bolt://127.0.0.1:1", "neo4j", "wrong")
    yield client
    await client.close()


@dataclass
class Seed:
    customer_a: int
    customer_b: int
    users: dict[str, SysUser]


@pytest.fixture
async def seed(db_session) -> Seed:
    names = ["wangjianguo", "chenxiulan", "zhangxiaoming", "advisor_li", "advisor_zhou", "manager_sun", "risk_qian", "admin"]
    rows = (await db_session.scalars(select(SysUser).where(SysUser.username.in_(names)))).all()
    users = {u.username: u for u in rows}
    if set(names) - set(users):
        pytest.skip(f"种子数据没有导入（缺 {sorted(set(names) - set(users))}），先运行 scripts/seed_data.py")
    return Seed(users["wangjianguo"].id, users["chenxiulan"].id, users)


@pytest.fixture
async def wjg_twin(db_session, seed) -> SysUser:
    """临时第二位"王建国"，挂在周雨桐名下。

    OQ-50 删除种子里的重名客户后，同名消歧用例改为自建：db_session 结束回滚，不落库。
    原始王建国在李明哲名下，这一位在周雨桐名下，授权范围用例才能验证"按名下收窄"。
    """
    from decimal import Decimal

    from app.model.entities import FinCustomerProfile, SysRole, SysUserRole

    role = (
        await db_session.scalars(select(SysRole).where(SysRole.code == "customer"))
    ).first()
    user = SysUser(
        username=f"t_wjg_twin_{uuid.uuid4().hex[:8]}",
        password_hash="t",
        user_type="CUSTOMER",
        customer_level="普通",
        real_name="王建国",
        phone="13799990001",
    )
    db_session.add(user)
    await db_session.flush()
    if role is not None:
        db_session.add(SysUserRole(user_id=user.id, role_id=role.id))
    db_session.add(
        FinCustomerProfile(
            customer_id=user.id,
            advisor_id=seed.users["advisor_zhou"].id,
            manager_id=seed.users["manager_sun"].id,
            risk_level="进取型",
            risk_level_code="C4",
            annual_income=Decimal("500000"),
            total_assets=Decimal("2000000"),
        )
    )
    await db_session.flush()
    return user


async def ask(
    db,
    user: SysUser,
    text: str,
    *,
    customer_id: int | None = None,
    sid: str | None = None,
    graph_client: Neo4jClient | None = None,
    stream: bool = False,
):
    """直接调用投顾 Agent（不经 HTTP）；stream=True 时走流式并返回 final 回复。"""
    sid = sid or new_sid()
    await get_short_term_memory().ensure_session(sid, user.id, db)
    req = AgentRequest(
        session_id=sid, message=text, principal=principal_from_user(user), customer_id=customer_id, trace_id="trace-t"
    )
    agent = AdvisorAgent(graph_client=graph_client)
    if not stream:
        return await agent.handle(req, db)
    final = None
    async for ev in agent.handle_stream(req, db):
        if ev.type == "final":
            final = ev.data
    assert final is not None
    return final
