"""种子数据（表设计第十节）与逻辑外键巡检（sql/03_integrity_check.sql）。

巡检测试读的是已提交的数据：需要先运行过 scripts/seed_data.py（或 init_db.py）。
"""

from __future__ import annotations

import re
from datetime import date

import pytest
from sqlalchemy import bindparam, select, text

from app.core.security.security import verify_password
from app.model.entities import FinCustomerProfile, SysUser
from scripts.init_db import run_integrity_check
from scripts.seed_data import CUSTOMERS, EMPLOYEES, ORDINARY_CUSTOMERS, SEED_PASSWORD, all_customers, seed_all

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
    assert len(rows) == 33
    counts = dict(rows)
    assert counts["conversation_session.user_id → 用户"] == 0
    assert counts["conversation_session.customer_id → 客户"] == 0
    assert counts["conversation_archive.session_id → 会话"] == 0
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


# ---------------------------------------------------------------------------
# D4 种子补全：普通客户 16 位、持仓约 130 条、流水约 600 条（表设计第十节、DR-02）
# ---------------------------------------------------------------------------
async def _scalar(db_session, sql: str):
    return (await db_session.execute(text(sql))).scalar()


async def test_ordinary_customers_are_balanced(db_session):
    await seed_all(db_session)
    assert len(ORDINARY_CUSTOMERS) == 16
    rows = (
        await db_session.execute(
            select(FinCustomerProfile.risk_level_code, FinCustomerProfile.advisor_id, FinCustomerProfile.manager_id)
            .join(SysUser, SysUser.id == FinCustomerProfile.customer_id)
            .where(SysUser.username.in_([c["user"]["username"] for c in ORDINARY_CUSTOMERS]))
        )
    ).all()
    assert len(rows) == 16
    levels = {code: sum(1 for r in rows if r[0] == code) for code in ("C1", "C2", "C3", "C4", "C5")}
    assert levels == {"C1": 3, "C2": 4, "C3": 4, "C4": 3, "C5": 2}
    # 两个顾问 × 两个经理的 4 种组合各 4 位
    pairs = {(r[1], r[2]) for r in rows}
    assert len(pairs) == 4
    for c in ORDINARY_CUSTOMERS:
        assert re.fullmatch(r"1[3-9]\d{9}", c["user"]["phone"])
        assert len(c["user"]["id_card"]) == 18
    assert len({c["user"]["id_card"] for c in ORDINARY_CUSTOMERS}) == 16


async def test_seeded_holdings_and_transactions_follow_dr02(db_session):
    await seed_all(db_session)
    n_holdings = await _scalar(db_session, "select count(*) from fin_holdings")
    n_txn = await _scalar(db_session, "select count(*) from fin_transaction")
    assert 110 <= n_holdings <= 150
    assert 500 <= n_txn <= 700

    # 每位有画像的种子客户 2–6 条持仓，同一客户同一产品一条（唯一索引也保证）。
    # 只统计种子客户：联调、验收用的专用测试客户（如 D6 的 zz_d6test，保留到 D9）不受种子规划约束
    seed_usernames = [c["user"]["username"] for c in all_customers(date.today()) if c["profile"] is not None]
    per_customer = (
        await db_session.execute(
            text(
                "select count(*) from fin_holdings h join sys_user u on u.id = h.customer_id "
                "where u.username in :names group by h.customer_id"
            ).bindparams(bindparam("names", expanding=True)),
            {"names": seed_usernames},
        )
    ).scalars().all()
    assert len(per_customer) == len(seed_usernames)
    assert min(per_customer) >= 2 and max(per_customer) <= 6

    # 以下规则只约束种子数据：业务操作、监测提交产生的流水（如 D6 测试客户当天的申赎、转账）不在此列
    checks = {
        "单笔超过总资产 120%": "select count(*) from fin_transaction t "
        "join fin_customer_profile p on p.customer_id = t.customer_id "
        "where t.source = '种子数据' and t.amount > p.total_assets * 1.2",
        "交易不晚于开户日": "select count(*) from fin_transaction t join sys_user u on u.id = t.customer_id "
        "where t.source = '种子数据' and date(t.trade_time) <= u.open_date",
        "申购不晚于最早风评": "select count(*) from fin_transaction t join (select customer_id, min(assessment_date) d "
        "from fin_risk_assessment group by customer_id) a on a.customer_id = t.customer_id "
        "where t.source = '种子数据' and t.transaction_type = '申购' and date(t.trade_time) <= a.d",
        "流水不是已确认": "select count(*) from fin_transaction t where t.source = '种子数据' and t.status <> '已确认'",
        "monitored_at 不等于 trade_time": "select count(*) from fin_transaction t "
        "where t.source = '种子数据' and t.monitored_at <> t.trade_time",
        "不在近 90 天内": "select count(*) from fin_transaction t where t.source = '种子数据' and "
        "(t.trade_time < date_sub(curdate(), interval 90 day) or t.trade_time >= curdate())",
        "确认日不晚于交易日": "select count(*) from fin_transaction t where t.source = '种子数据' and "
        "t.transaction_type <> '转账' and t.confirm_date <= date(t.trade_time)",
        "持仓份额与流水对不上": "select count(*) from fin_holdings h join sys_user u on u.id = h.customer_id "
        "where u.username in :names and abs(h.shares - ("
        "select coalesce(sum(case transaction_type when '申购' then shares when '赎回' then -shares end), 0) "
        "from fin_transaction t where t.customer_id = h.customer_id and t.product_id = h.product_id)) > 0.0001",
        "持仓产品不是在售": "select count(*) from fin_holdings h join fin_product p on p.id = h.product_id "
        "where p.status <> '在售'",
    }
    for name, sql in checks.items():
        stmt = text(sql)
        params = {}
        if ":names" in sql:
            stmt, params = stmt.bindparams(bindparam("names", expanding=True)), {"names": seed_usernames}
        assert (await db_session.execute(stmt, params)).scalar_one() == 0, name

    # 15:00 前后都有申购（DR-02 分日），确认日按截点算
    before, after = (
        await db_session.execute(
            text("select sum(time(trade_time) < '15:00:00'), sum(time(trade_time) >= '15:00:00') "
                 "from fin_transaction where transaction_type = '申购'")
        )
    ).one()
    assert before > 50 and after > 50


async def test_holding_levels_within_suitability_cap(db_session):
    """持仓产品等级不超过客户可购上限（矩阵 + 无收入低资产压到 R2）。"""
    await seed_all(db_session)
    bad = await _scalar(
        db_session,
        "select count(*) from fin_holdings h join fin_product p on p.id = h.product_id "
        "join fin_customer_profile c on c.customer_id = h.customer_id "
        "where cast(substr(p.risk_level, 2) as unsigned) > cast(substr(c.risk_level_code, 2) as unsigned) "
        "or (c.annual_income = 0 and c.total_assets < 10000 and p.risk_level not in ('R1', 'R2'))",
    )
    assert bad == 0
