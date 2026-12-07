# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""可选客户列表接口（API 2.5）：按角色范围、关键字模糊搜索、参数校验、敏感字段不落。

数据在回滚事务里自建，只断言本次测试造出来的记录（world 的 cust1/cust2 加补造的三个客户）。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.model.entities import FinCustomerProfile, SysUser, SysUserRole
from tests.conftest import _TEST_HASH, login

pytestmark = pytest.mark.db

_URL = "/api/customer/list"
# 本测试自建的所有客户 key：范围断言只在这批记录里判定，不受库里其他客户影响
OWN_KEYS = ("cust1", "cust2", "cust3", "noprofile", "wild")


async def _headers(client, key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {await login(client, f't_{key}')}"}


@pytest.fixture
async def customer_world(db_session, world):
    """在 world 之外补造：cust3 有画像无归属、noprofile 无画像、wild 姓名含 % 和 _。"""
    cust1 = world.users["cust1"]  # 张三，手机 13812345678，advisor1/manager1 名下
    # cust2 = 李四，无手机，advisor2/manager2 名下（world 已造好）

    cust3 = SysUser(
        username="t_cust3",
        password_hash=_TEST_HASH,
        user_type="CUSTOMER",
        customer_level="普通",
        real_name="王五",
        phone="13911112222",
    )
    noprofile = SysUser(
        username="t_noprofile",
        password_hash=_TEST_HASH,
        user_type="CUSTOMER",
        customer_level="普通",
        real_name="赵六",
        phone="13733334444",
    )
    wild = SysUser(
        username="t_wild",
        password_hash=_TEST_HASH,
        user_type="CUSTOMER",
        customer_level="普通",
        real_name="钱%_七",
        phone="13655556666",
    )
    db_session.add_all([cust3, noprofile, wild])
    await db_session.flush()
    for u in (cust3, noprofile, wild):
        db_session.add(SysUserRole(user_id=u.id, role_id=world.roles["customer"].id))
    # cust3 有画像但既不归任何测试顾问也不归任何测试经理（advisor_id/manager_id 为空）
    db_session.add(FinCustomerProfile(customer_id=cust3.id, risk_level="进取型", risk_level_code="C4"))
    world.users["cust3"] = cust3
    world.users["noprofile"] = noprofile
    world.users["wild"] = wild
    # cust1 画像补上风险等级，便于断言字段
    prof = await db_session.scalar(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cust1.id))
    prof.risk_level = "稳健型"
    prof.risk_level_code = "C2"
    await db_session.flush()
    return world


def _own_ids(world):
    return {k: world.users[k].id for k in OWN_KEYS}


async def _list(client, key: str, **params):
    return await client.get(_URL, params=params, headers=await _headers(client, key))


# ---------------------------------------------------------------------------
# 范围：角色 → 期望可见的自建客户 key（参数化一张表）
# ---------------------------------------------------------------------------
SCOPE_CASES = [
    # (登录用户, 期望看到的自建客户 key, 说明)
    ("advisor1", {"cust1"}, "顾问只看到advisor_id为本人的客户"),
    ("advisor2", {"cust2"}, "另一顾问只看到另一批"),
    ("manager1", {"cust1"}, "经理只看到manager_id为本人的客户"),
    ("manager2", {"cust2"}, "另一经理只看到另一批"),
    ("risk", {"cust1", "cust2", "cust3", "noprofile", "wild"}, "风控专员看到全部含无画像"),
    ("admin", {"cust1", "cust2", "cust3", "noprofile", "wild"}, "管理员看到全部含无画像"),
]


@pytest.mark.parametrize("key,expected,desc", SCOPE_CASES, ids=[c[2] for c in SCOPE_CASES])
async def test_scope_by_role(client, customer_world, key, expected, desc):
    resp = await _list(client, key, page_size=50)
    assert resp.status_code == 200, resp.text
    ids = _own_ids(customer_world)
    got = {k for k, cid in ids.items() if cid in {i["customer_id"] for i in resp.json()["data"]["items"]}}
    assert got == expected, desc


@pytest.mark.parametrize("key", ["cust1", "analyst"], ids=["客户本人403", "内部员工403"])
async def test_customer_and_analyst_forbidden(client, customer_world, key):
    resp = await _list(client, key)
    assert resp.status_code == 403, resp.text


async def test_no_profile_customer_has_profile_false(client, customer_world):
    resp = await _list(client, "risk", keyword="赵六")
    mine = [i for i in resp.json()["data"]["items"] if i["customer_id"] == customer_world.users["noprofile"].id]
    assert len(mine) == 1
    assert mine[0]["has_profile"] is False
    assert mine[0]["risk_level_code"] is None


async def test_advisor_cannot_see_no_profile_customer(client, customer_world):
    # 无画像客户赵六对顾问不可见（归属判定依赖画像行，与 _in_customer_scope 一致）
    resp = await _list(client, "advisor1", keyword="赵六")
    assert resp.status_code == 200, resp.text
    assert customer_world.users["noprofile"].id not in {i["customer_id"] for i in resp.json()["data"]["items"]}


async def test_ownerless_profile_invisible_to_advisors(client, customer_world):
    # cust3 有画像但 advisor_id/manager_id 为空，顾问和经理都看不到
    for key in ("advisor1", "manager1"):
        resp = await _list(client, key, keyword="王五")
        assert customer_world.users["cust3"].id not in {i["customer_id"] for i in resp.json()["data"]["items"]}


# ---------------------------------------------------------------------------
# 搜索
# ---------------------------------------------------------------------------
async def test_search_by_name(client, customer_world):
    resp = await _list(client, "risk", keyword="张三")
    assert customer_world.users["cust1"].id in {i["customer_id"] for i in resp.json()["data"]["items"]}


async def test_search_by_phone_tail(client, customer_world):
    resp = await _list(client, "risk", keyword="5678")
    assert customer_world.users["cust1"].id in {i["customer_id"] for i in resp.json()["data"]["items"]}
    # 只按尾号匹配：手机中间一段 3812 搜不到
    resp2 = await _list(client, "risk", keyword="3812")
    assert customer_world.users["cust1"].id not in {i["customer_id"] for i in resp2.json()["data"]["items"]}


async def test_percent_and_underscore_are_literal(client, customer_world):
    # 钱%_七：% 和 _ 必须当字面量；若当通配符，%_ 会匹配几乎所有两字符以上的姓名
    resp = await _list(client, "risk", keyword="%_")
    items = resp.json()["data"]["items"]
    mine = [i for i in items if i["customer_id"] in set(_own_ids(customer_world).values())]
    assert [i["customer_id"] for i in mine] == [customer_world.users["wild"].id]


async def test_pure_percent_matches_only_literal(client, customer_world):
    # 单独的 % 作为字面量：自建客户里只有姓名真含 % 的 钱%_七 命中
    resp = await _list(client, "risk", keyword="%")
    ids = {i["customer_id"] for i in resp.json()["data"]["items"] if i["customer_id"] in set(_own_ids(customer_world).values())}
    assert ids == {customer_world.users["wild"].id}


# ---------------------------------------------------------------------------
# 参数与字段
# ---------------------------------------------------------------------------
async def test_page_size_over_50_rejected(client, customer_world):
    resp = await _list(client, "risk", page_size=51)
    assert resp.status_code == 400, resp.text


async def test_pagination(client, customer_world):
    resp1 = await _list(client, "risk", page_size=2, page=1)
    resp2 = await _list(client, "risk", page_size=2, page=2)
    d1, d2 = resp1.json()["data"], resp2.json()["data"]
    assert len(d1["items"]) == 2 and len(d2["items"]) == 2
    assert not {i["customer_id"] for i in d1["items"]} & {i["customer_id"] for i in d2["items"]}
    assert d1["page"] == 1 and d1["page_size"] == 2 and d1["total"] >= 5


async def test_fields_no_sensitive_data(client, customer_world):
    resp = await _list(client, "risk", keyword="张三")
    mine = [i for i in resp.json()["data"]["items"] if i["customer_id"] == customer_world.users["cust1"].id]
    assert len(mine) == 1
    item = mine[0]
    # 只有契约里的五个字段
    assert set(item) == {"customer_id", "name", "phone_tail", "risk_level_code", "has_profile"}
    assert item["name"] == "张三"  # 员工看全名（API 1.5）
    assert item["phone_tail"] == "5678"
    assert item["risk_level_code"] == "C2"
    assert item["has_profile"] is True
    # 响应全文里不出现完整手机号、证件号、银行卡字段
    body = resp.text
    assert "13812345678" not in body
    assert '"id_card"' not in body and '"phone"' not in body and '"bank_card"' not in body


async def test_no_phone_customer_empty_tail(client, customer_world):
    resp = await _list(client, "risk", keyword="李四")
    mine = [i for i in resp.json()["data"]["items"] if i["customer_id"] == customer_world.users["cust2"].id]
    assert len(mine) == 1
    assert mine[0]["phone_tail"] == ""


async def test_sorted_by_name_then_id(client, customer_world):
    resp = await _list(client, "risk", page_size=50)
    items = resp.json()["data"]["items"]
    keys = [(i["name"], i["customer_id"]) for i in items]
    assert keys == sorted(keys)
