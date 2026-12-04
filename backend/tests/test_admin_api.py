"""用户与角色管理接口（API 2.13）。所有写入都在回滚的事务里。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.security import perm_cache
from app.model.entities import SysPermission, SysUserRole
from tests.conftest import login

pytestmark = pytest.mark.db


@pytest.fixture
async def admin_h(client, world, redis_clean):
    return {"Authorization": f"Bearer {await login(client, 't_admin')}"}


async def _perm_ids(db, *codes):
    rows = (await db.scalars(select(SysPermission).where(SysPermission.code.in_(codes)))).all()
    return [p.id for p in rows]


async def test_non_admin_roles_get_403(client, world, redis_clean):
    for key in ("cust1", "advisor1", "manager1", "risk"):
        h = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
        for method, path in (("GET", "/api/admin/users"), ("GET", "/api/admin/roles"),
                             ("GET", "/api/admin/permissions"), ("POST", "/api/admin/roles")):
            resp = await client.request(method, path, headers=h, json={"code": "x_y", "name": "x"})
            assert resp.status_code == 403, (key, path)


async def test_list_users_masked_and_filtered(client, world, admin_h):
    resp = await client.get("/api/admin/users", params={"user_type": "CUSTOMER", "page_size": 100}, headers=admin_h)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert set(data) == {"items", "total", "page", "page_size"}
    me = next(u for u in data["items"] if u["username"] == "t_cust1")
    assert me["phone"] == "138****5678"
    assert me["real_name"] == "张三"  # 员工视图显示全名（API 1.5）
    assert "bank_card" not in me and "password_hash" not in me
    assert [r["code"] for r in me["roles"]] == ["customer"]
    assert all(u["user_type"] == "CUSTOMER" for u in data["items"])
    assert me["create_time"].endswith("+08:00")


async def test_list_users_rejects_bad_filter_and_page_size(client, world, admin_h):
    assert (await client.get("/api/admin/users", params={"page_size": 101}, headers=admin_h)).status_code == 400
    assert (await client.get("/api/admin/users", params={"status": "x"}, headers=admin_h)).status_code == 400


async def test_permissions_grouped_by_module(client, world, admin_h):
    data = (await client.get("/api/admin/permissions", headers=admin_h)).json()["data"]
    modules = {g["module"]: [p["code"] for p in g["permissions"]] for g in data}
    assert "system.role.manage" in modules["system"]
    assert sum(len(v) for v in modules.values()) == 31


async def test_role_lifecycle(client, world, admin_h, db_session):
    resp = await client.post("/api/admin/roles", json={"code": "t_auditor", "name": "审计员"}, headers=admin_h)
    assert resp.status_code == 200
    role = resp.json()["data"]
    assert role["is_builtin"] is False and role["status"] == "启用" and role["permissions"] == []

    dup = await client.post("/api/admin/roles", json={"code": "t_auditor", "name": "x"}, headers=admin_h)
    assert dup.status_code == 400
    bad = await client.post("/api/admin/roles", json={"code": "Bad Code", "name": "x"}, headers=admin_h)
    assert bad.status_code == 400

    ids = await _perm_ids(db_session, "alert.view", "workorder.view")
    resp = await client.put(f"/api/admin/roles/{role['id']}/permissions", json={"permission_ids": ids}, headers=admin_h)
    assert sorted(resp.json()["data"]["permissions"]) == ["alert.view", "workorder.view"]

    resp = await client.patch(
        f"/api/admin/roles/{role['id']}", json={"name": "审计", "status": "停用"}, headers=admin_h
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["name"] == "审计" and resp.json()["data"]["status"] == "停用"

    listed = (await client.get("/api/admin/roles", headers=admin_h)).json()["data"]
    assert {r["code"] for r in listed} >= {"customer", "advisor", "manager", "risk_officer", "admin", "t_auditor"}


async def test_builtin_role_cannot_be_disabled_or_renamed(client, world, admin_h):
    rid = world.roles["advisor"].id
    resp = await client.patch(f"/api/admin/roles/{rid}", json={"status": "停用"}, headers=admin_h)
    assert resp.status_code == 400
    resp = await client.patch(f"/api/admin/roles/{rid}", json={"name": "顾问"}, headers=admin_h)
    assert resp.status_code == 400
    resp = await client.patch(f"/api/admin/roles/{rid}", json={"remark": "备注可以改"}, headers=admin_h)
    assert resp.status_code == 200


async def test_unknown_role_and_permission_ids(client, world, admin_h):
    assert (await client.patch("/api/admin/roles/999999999", json={}, headers=admin_h)).status_code == 404
    resp = await client.put(
        f"/api/admin/roles/{world.roles['advisor'].id}/permissions", json={"permission_ids": [999999999]},
        headers=admin_h,
    )
    assert resp.status_code == 400


async def test_admin_role_must_keep_role_manage(client, world, admin_h, db_session):
    ids = await _perm_ids(db_session, "system.user.view")
    resp = await client.put(
        f"/api/admin/roles/{world.roles['admin'].id}/permissions", json={"permission_ids": ids}, headers=admin_h
    )
    assert resp.status_code == 400


async def test_grant_change_invalidates_cache_and_takes_effect_next_request(client, world, admin_h, db_session):
    adv_h = {"Authorization": f"Bearer {await login(client, 't_advisor1')}"}
    assert (await client.get("/api/admin/permissions", headers=adv_h)).status_code == 403
    advisor_id = world.users["advisor1"].id
    assert await perm_cache.get_cached(advisor_id) is not None

    role_id = world.roles["advisor"].id
    roles = (await client.get("/api/admin/roles", headers=admin_h)).json()["data"]
    current = next(r for r in roles if r["id"] == role_id)
    ids = await _perm_ids(db_session, *current["permissions"], "system.role.manage")
    resp = await client.put(f"/api/admin/roles/{role_id}/permissions", json={"permission_ids": ids}, headers=admin_h)
    assert resp.status_code == 200
    assert await perm_cache.get_cached(advisor_id) is None
    assert (await client.get("/api/admin/permissions", headers=adv_h)).status_code == 200


async def test_replace_user_roles_syncs_employee_role(client, world, admin_h, db_session):
    risk = world.users["risk"]
    resp = await client.put(
        f"/api/admin/users/{risk.id}/roles", json={"role_ids": [world.roles["manager"].id]}, headers=admin_h
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["employee_role"] == "客户经理"
    assert [r["code"] for r in data["roles"]] == ["manager"]
    links = (await db_session.scalars(select(SysUserRole).where(SysUserRole.user_id == risk.id))).all()
    assert [link.role_id for link in links] == [world.roles["manager"].id]
    assert links[0].granted_by == world.users["admin"].id


async def test_replace_user_roles_rules(client, world, admin_h):
    r = world.roles
    u = world.users

    async def put(uid, ids):
        return await client.put(f"/api/admin/users/{uid}/roles", json={"role_ids": ids}, headers=admin_h)

    # 客户不能绑员工角色；员工不能绑 customer；必须恰好一个内置角色
    assert (await put(u["cust1"].id, [r["advisor"].id])).status_code == 400
    assert (await put(u["risk"].id, [r["customer"].id])).status_code == 400
    assert (await put(u["risk"].id, [r["risk_officer"].id, r["admin"].id])).status_code == 400
    assert (await put(u["risk"].id, [])).status_code == 400
    # 名下有客户的顾问不能改岗位（逻辑外键类型要求）
    resp = await put(u["advisor1"].id, [r["manager"].id])
    assert resp.status_code == 400 and "advisor_id" in resp.json()["message"]
    # 不存在的用户
    assert (await put(999999999, [r["admin"].id])).status_code == 404


async def test_cannot_remove_last_active_admin(client, world, admin_h, db_session):
    from app.model.entities import SysUser

    # 回滚事务里把其他管理员（如种子 admin）都禁用，只剩 t_admin
    others = (
        await db_session.scalars(
            select(SysUser).where(SysUser.employee_role == "管理员", SysUser.id != world.users["admin"].id)
        )
    ).all()
    for o in others:
        o.status = "禁用"
    await db_session.flush()
    resp = await client.put(
        f"/api/admin/users/{world.users['admin'].id}/roles", json={"role_ids": [world.roles["advisor"].id]},
        headers=admin_h,
    )
    assert resp.status_code == 400
