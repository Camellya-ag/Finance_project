"""无画像时的查询权限和归属边界。"""

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.model.entities import FinCustomerProfile, SysPermission, SysRole, SysRolePermission
from tests.conftest import World, _add_user

pytestmark = pytest.mark.db


@pytest.fixture
async def world(db_session):
    """仅用现有角色，在回滚事务中创建测试身份，不执行种子函数。"""
    w = World()
    for role in (await db_session.scalars(select(SysRole))).all():
        w.roles[role.code] = role
    for name, role in (
        ("advisor1", "advisor"),
        ("advisor2", "advisor"),
        ("manager1", "manager"),
        ("analyst", "analyst"),
        ("cust1", "customer"),
        ("cust2", "customer"),
        ("missing", "customer"),
    ):
        await _add_user(db_session, w, name, role)
    for cust, advisor in (("cust1", "advisor1"), ("cust2", "advisor2")):
        db_session.add(
            FinCustomerProfile(
                customer_id=w.users[cust].id,
                advisor_id=w.users[advisor].id,
                risk_level="保守型",
                risk_level_code="C1",
                assessment_valid_until=date.today() + timedelta(days=30),
            )
        )
    await db_session.flush()
    return w


@pytest.mark.parametrize(
    ("who", "target", "status", "message"),
    [
        ("advisor1", "missing", 404, "该客户还没有画像，请先创建"),
        ("manager1", "missing", 404, "该客户还没有画像，请先创建"),
        ("advisor1", "cust2", 403, None),
        ("advisor1", "cust1", 200, None),
        ("advisor1", "absent", 404, "客户不存在"),
        ("analyst", "missing", 403, None),
    ],
)
async def test_profile_missing_ownership_matrix(
    client, world, db_session, login_as, redis_profile_clean, who, target, status, message
):
    if who == "manager1":
        permission = await db_session.scalar(select(SysPermission).where(SysPermission.code == "profile.edit"))
        db_session.add(SysRolePermission(role_id=world.roles["manager"].id, permission_id=permission.id))
        await db_session.flush()
    customer_id = 999999999 if target == "absent" else world.users[target].id
    response = await client.get(f"/api/profile/{customer_id}", headers=await login_as(who))
    assert response.status_code == status, response.text
    if message:
        assert response.json()["message"] == message
