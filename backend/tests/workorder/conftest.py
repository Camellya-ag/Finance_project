"""工单测试的公共夹具。

- make_order：直接在回滚事务里插一条工单（不发事件），任意类型/状态/归属。
- login_as：login_as("advisor1") → 带 Bearer 的请求头。
"""

from __future__ import annotations

import pytest

from app.model.entities import BizWorkOrder, FinCustomerProfile, SysUser, SysUserRole
from app.service import workorder_states as st
from tests.conftest import _TEST_HASH, login


@pytest.fixture
def login_as(client):
    async def _login(key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {await login(client, f't_{key}')}"}

    return _login


@pytest.fixture
async def add_customer(db_session, world):
    """补造客户：add_customer("cust3", advisor="advisor1", manager="manager1")"""

    async def _add(key: str, *, advisor: str | None = None, manager: str | None = None, **kw) -> SysUser:
        user = SysUser(
            username=f"t_{key}",
            password_hash=_TEST_HASH,
            user_type="CUSTOMER",
            customer_level="普通",
            real_name=kw.pop("real_name", "补造客户"),
            **kw,
        )
        db_session.add(user)
        await db_session.flush()
        db_session.add(SysUserRole(user_id=user.id, role_id=world.roles["customer"].id))
        db_session.add(
            FinCustomerProfile(
                customer_id=user.id,
                advisor_id=world.users[advisor].id if advisor else None,
                manager_id=world.users[manager].id if manager else None,
            )
        )
        await db_session.flush()
        world.users[key] = user
        return user

    return _add


@pytest.fixture
async def make_order(db_session, world):
    """直接插一条工单。make_order(customer="cust1", order_type="投诉建议", status="待处理", ...)"""

    async def _make(
        *,
        customer: str = "cust1",
        order_type: str = "投诉建议",
        status: str = "待处理",
        current_node: str = "初审",
        submitter: str = "manager1",
        handler: str | None = None,
        priority: str = "普通",
        alert_id: int | None = None,
        transaction_id: int | None = None,
        biz_content: dict | None = None,
    ) -> BizWorkOrder:
        order = BizWorkOrder(
            work_order_no=st.new_work_order_no(),
            order_type=order_type,
            customer_id=world.users[customer].id,
            submitter_id=world.users[submitter].id,
            handler_id=world.users[handler].id if handler else None,
            priority=priority,
            status=status,
            current_node=current_node,
            biz_content=biz_content or {"说明": "测试工单"},
            flow_log=[st.flow_entry(None, "待处理", world.users[submitter].id, "create")],
            alert_id=alert_id,
            transaction_id=transaction_id,
        )
        db_session.add(order)
        await db_session.flush()
        return order

    return _make
