"""种子数据（表设计第十节）与逻辑外键巡检（sql/03_integrity_check.sql）。

巡检测试读的是已提交的数据：需要先运行过 scripts/seed_data.py（或 init_db.py）。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.security.security import verify_password
from app.model.entities import FinCustomerProfile, SysUser
from scripts.init_db import run_integrity_check
from scripts.seed_data import CUSTOMERS, EMPLOYEES, SEED_PASSWORD, seed_all

pytestmark = pytest.mark.db

EXPECTED_LEVELS = {
    "zhangxiaoming": "C2",
    "wangjianguo": "C4",
    "chenxiulan": "C1",
    "liwei": "C3",
    "zhaopeng": "C5",
    "customer_a": "C4",
    "customer_b": "C1",
}


def test_integrity_check_all_zero_after_seeding():
    rows = run_integrity_check()
    assert len(rows) == 30
    assert [r for r in rows if r[1] != 0] == []


async def test_seed_is_idempotent(db_session):
    await seed_all(db_session)  # 库里已是种子状态时也不应有变化；未种子时先写入（随事务回滚）
    second = await seed_all(db_session)
    assert not second.changed, second.counts


async def test_seeded_people_and_ownership(db_session):
    await seed_all(db_session)
    users = {u.username: u for u in (await db_session.scalars(select(SysUser))).all()}
    for e in EMPLOYEES:
        assert users[e["username"]].employee_role == e["employee_role"]
    assert users["system"].status == "禁用"

    profiles = {
        p.customer_id: p for p in (await db_session.scalars(select(FinCustomerProfile))).all()
    }
    by_id = {u.id: u.username for u in users.values()}
    advisors, managers = set(), set()
    for c in CUSTOMERS:
        u = users[c["user"]["username"]]
        p = profiles[u.id]
        assert p.risk_level_code == EXPECTED_LEVELS[u.username]
        advisors.add(by_id[p.advisor_id])
        managers.add(by_id[p.manager_id])
    # 两个顾问、两个经理都有名下客户（NFR-12 的"只能操作自己名下客户"要用到）
    assert advisors == {"advisor_li", "advisor_zhou"}
    assert managers == {"manager_sun", "manager_wu"}
    # 同名客户手机尾号不同（FR-507）
    assert users["wangjianguo"].phone[-4:] != users["customer_a"].phone[-4:]
    assert users["chenxiulan"].phone[-4:] != users["customer_b"].phone[-4:]
    assert verify_password(SEED_PASSWORD, users["advisor_li"].password_hash)


def test_fake_id_cards_have_valid_checksum():
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    for c in CUSTOMERS:
        idc = c["user"]["id_card"]
        assert len(idc) == 18
        total = sum(int(d) * w for d, w in zip(idc[:17], weights, strict=True))
        assert idc[17] == "10X98765432"[total % 11]
        assert idc[6:14] == c["user"]["birth_date"].strftime("%Y%m%d")
