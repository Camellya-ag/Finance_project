"""测试公共夹具。

- 连接本机 wealth 库（app_rw）。凡是写库的测试都用 db_session：外层事务在测试结束时回滚，
  服务里的 commit 只释放保存点（join_transaction_mode="create_savepoint"），不会落库。
- Redis 用 15 号库，测试结束后删掉本次测试写过的 perm:* 键，不碰 0 号库。
- 日志写到临时目录，不污染 backend/logs。
"""

from __future__ import annotations

import os
import tempfile

# 必须在导入 app 之前设置：settings 第一次读取时缓存
os.environ["REDIS_URL"] = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
os.environ["LOG_DIR"] = tempfile.mkdtemp(prefix="wealth-test-logs-")
os.environ["LOGIN_RATE_LIMIT_ENABLED"] = "false"

import bcrypt  # noqa: E402
import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.core.database import dispose_engines, get_db, get_engine, get_redis  # noqa: E402
from app.core.database.redis import close_redis  # noqa: E402
from app.main import create_app  # noqa: E402
from app.model.entities import FinCustomerProfile, SysRole, SysUser, SysUserRole  # noqa: E402
from scripts.seed_data import seed_rbac  # noqa: E402

TEST_PASSWORD = "Test@1234"
# 测试用低成本哈希（rounds=4），只在回滚的事务里使用
_TEST_HASH = bcrypt.hashpw(TEST_PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()


@pytest.fixture(scope="session", autouse=True)
async def _engine_lifecycle():
    yield
    await dispose_engines()
    await close_redis()


@pytest.fixture
async def db_session():
    """外层事务 + 保存点模式的会话。测试结束一律回滚。"""
    engine = get_engine()
    async with engine.connect() as conn:
        trans = await conn.begin()
        session = AsyncSession(
            bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False, autoflush=False
        )
        try:
            yield session
        finally:
            await session.close()
            await trans.rollback()


@pytest.fixture
async def redis_clean():
    """测试前后清理 15 号库里的 perm:* 键。"""
    r = get_redis()

    async def _clear():
        keys = [k async for k in r.scan_iter(match="perm:*")]
        if keys:
            await r.delete(*keys)

    await _clear()
    yield r
    await _clear()


@pytest.fixture(autouse=True)
def _no_background_extraction(monkeypatch):
    """记忆自动抽取的任务体（OQ-52）在所有测试里换成记录器：真任务开的是独立会话，
    不受 db_session 回滚保护，真跑会污染库里专用测试账号的画像；
    而且任务异步完成后 LLM 夹具可能已卸载，行为不可控。
    触发编排（_schedule_memory_extraction 的归属与门槛判断）照常执行，
    调用参数记录在 base_graph._extraction_calls，测试可断言。"""
    from app.ai.workflows import base_graph

    calls: list[dict] = []

    async def _record(**kwargs):
        calls.append(kwargs)

    base_graph._extraction_calls = calls  # type: ignore[attr-defined]
    monkeypatch.setattr(base_graph, "run_extraction_pass", _record)


class World:
    """在回滚事务里造的一组用户：6 种角色各若干，以及带归属的客户。"""

    def __init__(self) -> None:
        self.users: dict[str, SysUser] = {}
        self.roles: dict[str, SysRole] = {}


_EMPLOYEE = {
    "advisor": "理财顾问",
    "manager": "客户经理",
    "risk_officer": "风控专员",
    "admin": "管理员",
    "analyst": "内部员工",
}


async def _add_user(session, world: World, key: str, role_code: str, **kw) -> SysUser:
    if role_code == "customer":
        user = SysUser(
            username=f"t_{key}",
            password_hash=_TEST_HASH,
            user_type="CUSTOMER",
            customer_level="普通",
            real_name=kw.pop("real_name", "测试客户"),
            **kw,
        )
    else:
        user = SysUser(
            username=f"t_{key}",
            password_hash=_TEST_HASH,
            user_type="EMPLOYEE",
            employee_role=_EMPLOYEE[role_code],
            real_name=kw.pop("real_name", "测试员工"),
            **kw,
        )
    session.add(user)
    await session.flush()
    session.add(SysUserRole(user_id=user.id, role_id=world.roles[role_code].id))
    await session.flush()
    world.users[key] = user
    return user


@pytest.fixture
async def world(db_session) -> World:
    """seed_rbac（幂等）保证 6 个内置角色和权限存在，再造测试用户。全部随事务回滚。"""
    from sqlalchemy import select

    await seed_rbac(db_session)
    w = World()
    for role in (await db_session.scalars(select(SysRole))).all():
        w.roles[role.code] = role
    await _add_user(db_session, w, "advisor1", "advisor")
    await _add_user(db_session, w, "advisor2", "advisor")
    await _add_user(db_session, w, "manager1", "manager")
    await _add_user(db_session, w, "manager2", "manager")
    await _add_user(db_session, w, "risk", "risk_officer")
    await _add_user(db_session, w, "admin", "admin")
    await _add_user(db_session, w, "analyst", "analyst")
    await _add_user(db_session, w, "disabled", "advisor", status="禁用")
    c1 = await _add_user(db_session, w, "cust1", "customer", real_name="张三", phone="13812345678")
    c2 = await _add_user(db_session, w, "cust2", "customer", real_name="李四")
    db_session.add_all(
        [
            FinCustomerProfile(
                customer_id=c1.id, advisor_id=w.users["advisor1"].id, manager_id=w.users["manager1"].id
            ),
            FinCustomerProfile(
                customer_id=c2.id, advisor_id=w.users["advisor2"].id, manager_id=w.users["manager2"].id
            ),
        ]
    )
    await db_session.flush()
    return w


@pytest.fixture
async def client(db_session):
    """HTTP 客户端：应用的 get_db 换成测试会话，所有写入随测试回滚。"""
    app = create_app()

    async def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def login(client: AsyncClient, username: str, password: str = TEST_PASSWORD) -> str:
    resp = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["access_token"]
