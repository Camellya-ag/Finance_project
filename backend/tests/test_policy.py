"""authorize 三步判定（架构 4.2）：6 种角色、Agent 能力上限、对象级客户范围、权限缓存与失效、审计。"""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import select

from app.core.exceptions import ForbiddenError
from app.core.security import perm_cache
from app.core.security import policy as policy_mod
from app.core.security.policy import CustomerResource, authorize, register_agent_capabilities
from app.core.security.principal import principal_from_user
from app.model.entities import SysPermission
from app.service.rbac import RbacService

pytestmark = pytest.mark.db


@pytest.fixture
def P(world):
    return {k: principal_from_user(u) for k, u in world.users.items()}


async def _allowed(p, action, db, resource=None, via_agent=None) -> bool:
    try:
        await authorize(p, action, resource, via_agent, db=db)
        return True
    except ForbiddenError:
        return False


# ---------------------------------------------------------------- 第 1 步：角色级，6 种角色
ROLE_MATRIX = {
    # action: (customer, advisor, manager, risk_officer, admin, analyst)
    "chat.customer": (1, 1, 1, 1, 1, 1),
    "chat.advisor": (0, 1, 0, 1, 1, 0),
    "chat.analyst": (0, 1, 1, 1, 1, 1),
    "chat.operator": (0, 1, 1, 1, 0, 0),
    "chat.risk": (0, 0, 0, 1, 1, 0),
    "profile.view": (1, 1, 1, 1, 1, 0),
    "profile.edit": (0, 1, 0, 0, 0, 0),
    "assessment.view": (1, 1, 1, 1, 1, 0),
    "assessment.submit": (1, 1, 0, 0, 0, 0),
    "suitability.check": (1, 1, 1, 1, 1, 0),
    "transaction.view": (1, 1, 1, 1, 1, 0),
    "product.recommend": (0, 1, 0, 1, 1, 0),
    "graph.view": (0, 1, 0, 1, 1, 0),
    "graph.stats": (0, 1, 1, 1, 1, 1),
    "order.purchase": (0, 1, 0, 0, 0, 0),
    "order.transfer": (0, 0, 1, 0, 0, 0),
    "alert.handle": (0, 0, 0, 1, 0, 0),
    "alert.view": (0, 0, 0, 1, 1, 0),
    "workorder.view": (1, 1, 1, 1, 1, 0),
    "workorder.review": (0, 0, 0, 0, 1, 0),
    "knowledge.manage": (0, 0, 0, 0, 1, 0),
    "notification.view": (0, 1, 1, 1, 1, 1),
    "system.role.manage": (0, 0, 0, 0, 1, 0),
    "system.user.view": (0, 0, 0, 0, 1, 0),
}


@pytest.mark.parametrize("action", list(ROLE_MATRIX))
async def test_role_level_matrix(db_session, redis_clean, P, action):
    keys = ("cust1", "advisor1", "manager1", "risk", "admin", "analyst")
    got = tuple([int(await _allowed(P[k], action, db_session)) for k in keys])
    assert got == ROLE_MATRIX[action]


async def test_unknown_action_denied(db_session, redis_clean, P):
    assert not await _allowed(P["admin"], "no.such.permission", db_session)


async def test_admin_cannot_do_customer_business(db_session, redis_clean, P):
    for action in ("order.purchase", "order.redeem", "order.transfer", "order.contact"):
        assert not await _allowed(P["admin"], action, db_session)


# ---------------------------------------------------------------- 第 3 步：对象级
async def test_customer_self_only(db_session, redis_clean, world, P):
    me, other = world.users["cust1"].id, world.users["cust2"].id
    assert await _allowed(P["cust1"], "profile.view", db_session, CustomerResource(me))
    assert not await _allowed(P["cust1"], "profile.view", db_session, CustomerResource(other))


async def test_advisor_own_vs_other_customer(db_session, redis_clean, world, P):
    c1, c2 = world.users["cust1"].id, world.users["cust2"].id
    assert await _allowed(P["advisor1"], "order.purchase", db_session, CustomerResource(c1))
    assert not await _allowed(P["advisor1"], "order.purchase", db_session, CustomerResource(c2))
    assert await _allowed(P["advisor2"], "order.purchase", db_session, CustomerResource(c2))


async def test_manager_scope_uses_manager_id(db_session, redis_clean, world, P):
    c1, c2 = world.users["cust1"].id, world.users["cust2"].id
    assert await _allowed(P["manager1"], "order.transfer", db_session, CustomerResource(c1))
    assert not await _allowed(P["manager1"], "order.transfer", db_session, CustomerResource(c2))
    # 顾问身份不等于经理身份：advisor1 是 c1 的顾问，但没有转账权限
    assert not await _allowed(P["advisor1"], "order.transfer", db_session, CustomerResource(c1))


async def test_risk_officer_and_admin_see_all_customers(db_session, redis_clean, world, P):
    for key in ("risk", "admin"):
        for cust in ("cust1", "cust2"):
            assert await _allowed(P[key], "profile.view", db_session, CustomerResource(world.users[cust].id))


async def test_customer_without_profile_denied_for_advisor(db_session, redis_clean, world, P):
    # 员工自己的 id 没有画像
    assert not await _allowed(P["advisor1"], "profile.view", db_session, CustomerResource(world.users["admin"].id))
    assert not await _allowed(P["advisor1"], "profile.view", db_session, CustomerResource(2**62))


async def test_unknown_resource_type_denied(db_session, redis_clean, P):
    assert not await _allowed(P["admin"], "profile.view", db_session, resource={"customer_id": 1})


# ---------------------------------------------------------------- 第 2 步：Agent 能力上限
async def test_via_agent_unregistered_is_denied(db_session, redis_clean, P):
    assert not await _allowed(P["advisor1"], "chat.customer", db_session, via_agent="customer")


async def test_via_agent_capability_cap(db_session, redis_clean, world, P, monkeypatch):
    monkeypatch.setattr(policy_mod, "AGENT_CAPABILITIES", {})
    register_agent_capabilities("customer", {"chat.customer", "profile.view"})
    c1 = CustomerResource(world.users["cust1"].id)
    # 角色允许、Agent 也允许
    assert await _allowed(P["advisor1"], "profile.view", db_session, c1, via_agent="customer")
    # 角色允许申购，但客服 Agent 能力上限是只读（架构 4.2 的例子）
    assert await _allowed(P["advisor1"], "order.purchase", db_session, c1)
    assert not await _allowed(P["advisor1"], "order.purchase", db_session, c1, via_agent="customer")


# ---------------------------------------------------------------- 缓存与失效
async def test_permission_cache_populated_and_invalidated_on_grant_change(db_session, redis_clean, world, P):
    advisor = P["advisor1"]
    assert not await _allowed(advisor, "workorder.review", db_session)
    cached = await perm_cache.get_cached(advisor.user_id)
    assert cached is not None and "order.purchase" in cached and "workorder.review" not in cached
    ttl = await redis_clean.ttl(perm_cache.perm_key(advisor.user_id))
    assert 0 < ttl <= 300

    role = world.roles["advisor"]
    review = (await db_session.scalars(select(SysPermission).where(SysPermission.code == "workorder.review"))).one()
    svc = RbacService(db_session, P["admin"])
    role_perm_ids = [p.id for r, ps in await svc.list_roles() if r.id == role.id for p in ps]
    await svc.replace_role_permissions(role.id, [*role_perm_ids, review.id])

    # 授权变更后缓存键被删除，下一次判定读到新权限
    assert await redis_clean.exists(perm_cache.perm_key(advisor.user_id)) == 0
    assert await _allowed(advisor, "workorder.review", db_session)
    # 同角色的另一个顾问也立即生效
    assert await _allowed(P["advisor2"], "workorder.review", db_session)


async def test_cache_invalidated_on_user_role_change(db_session, redis_clean, world, P):
    p = P["manager2"]
    assert not await _allowed(p, "order.purchase", db_session)
    assert await redis_clean.exists(perm_cache.perm_key(p.user_id)) == 1
    # manager2 名下有 cust2，改岗位会被拒（见 admin 测试）；这里用 manager1 的副本：先移走名下客户
    svc = RbacService(db_session, P["admin"])
    from app.model.entities import FinCustomerProfile

    prof = (
        await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.manager_id == p.user_id))
    ).all()
    for row in prof:
        row.manager_id = world.users["manager1"].id
    await db_session.flush()
    await svc.replace_user_roles(p.user_id, [world.roles["advisor"].id])
    assert await redis_clean.exists(perm_cache.perm_key(p.user_id)) == 0
    p2 = principal_from_user(world.users["manager2"])
    assert p2.employee_role == "理财顾问"
    assert await _allowed(p2, "order.purchase", db_session)


async def test_disabled_role_grants_nothing(db_session, redis_clean, world, P):
    svc = RbacService(db_session, P["admin"])
    extra, _ = await svc.create_role("t_extra", "临时追加", None)
    review = (await db_session.scalars(select(SysPermission).where(SysPermission.code == "workorder.review"))).one()
    await svc.replace_role_permissions(extra.id, [review.id])
    advisor = world.users["advisor1"]
    await svc.replace_user_roles(advisor.id, [world.roles["advisor"].id, extra.id])
    assert await _allowed(P["advisor1"], "workorder.review", db_session)
    await svc.update_role(extra.id, name=None, remark=None, status="停用", fields_set={"status"})
    assert not await _allowed(P["advisor1"], "workorder.review", db_session)


async def test_redis_down_falls_back_to_db(db_session, world, P, monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnError

    class _Broken:
        async def smembers(self, *_a, **_k):
            raise RedisConnError("down")

        def pipeline(self, *_a, **_k):
            raise RedisConnError("down")

    monkeypatch.setattr(perm_cache, "get_redis", lambda: _Broken())
    assert await _allowed(P["advisor1"], "order.purchase", db_session)
    assert not await _allowed(P["advisor1"], "order.transfer", db_session)


# ---------------------------------------------------------------- 审计
async def test_every_denial_is_audited(db_session, redis_clean, world, P, caplog):
    caplog.set_level(logging.WARNING, logger="app.audit")
    await _allowed(P["cust1"], "order.purchase", db_session)
    await _allowed(P["cust1"], "profile.view", db_session, CustomerResource(world.users["cust2"].id))
    await _allowed(P["advisor1"], "chat.customer", db_session, via_agent="nope")
    records = [r.getMessage() for r in caplog.records if r.name == "app.audit"]
    assert len(records) == 3
    assert '"step": "role"' in records[0] and '"step": "object"' in records[1] and '"step": "agent"' in records[2]
    assert all('"event": "authz.denied"' in m for m in records)
