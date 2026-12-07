# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""种子数据的风评部分（D3，表设计第十节）：答卷总分与分档、有效期、边界客户。

全部在回滚的事务里执行；种子脚本幂等，重复运行也安全。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.model.entities import FinCustomerProfile, FinRiskAssessment, SysUser
from app.model.enums import questionnaire_level
from app.service.assessment import score_answers
from app.service.judge import compute_age
from scripts.seed_data import CUSTOMERS, all_customers, boundary_customers, seed_all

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


async def test_seeded_assessments_match_levels(db_session):
    """7 位样例客户：答卷重算总分 = risk_score，问卷等级与 5.11 一致，有效期晚于今天。"""
    await seed_all(db_session)
    users = {u.username: u for u in (await db_session.scalars(select(SysUser))).all()}
    rows = {
        r.customer_id: r
        for r in (await db_session.scalars(select(FinRiskAssessment))).all()
        if str(r.request_id).startswith("seed-")
    }
    today = date.today()
    for c in CUSTOMERS:
        username = c["user"]["username"]
        row = rows[users[username].id]
        assert score_answers(row.answers) == row.total_score, username  # 答卷与总分一致
        assert questionnaire_level(row.total_score) == EXPECTED_LEVELS[username], username  # OQ-24 / 5.11
        assert row.total_score == c["profile"]["risk_score"], username
        assert row.valid_until > today, username
        assert row.assessor_type == "AI评估" and row.operator_id is None

        profile = (
            await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == users[username].id))
        ).one()
        assert profile.risk_level_code == EXPECTED_LEVELS[username]  # 正式等级与 5.11 一致
        assert profile.assessment_valid_until == row.valid_until  # 冗余列与风评表一致

    # 张晓明：研判 63 分 C4、问卷 C2、正式取更保守的 C2 并标记人工复核（OQ-25）
    zxm = (
        await db_session.scalars(
            select(FinCustomerProfile).where(FinCustomerProfile.customer_id == users["zhangxiaoming"].id)
        )
    ).one()
    assert zxm.judge_score == 63 and zxm.judge_level_code == "C4"
    assert zxm.risk_level_code == "C2" and zxm.need_manual_review == 1


async def test_boundary_customers(db_session):
    await seed_all(db_session)
    users = {u.username: u for u in (await db_session.scalars(select(SysUser))).all()}
    profiles = {p.customer_id: p for p in (await db_session.scalars(select(FinCustomerProfile))).all()}
    rows = {
        r.customer_id: r
        for r in (await db_session.scalars(select(FinRiskAssessment))).all()
        if str(r.request_id).startswith("seed-")
    }
    today = date.today()

    # 年龄边界：17/81 岁标记需人工审核，18/80 岁不标（FR-205）
    ages = {"bound_age17": 17, "bound_age18": 18, "bound_age80": 80, "bound_age81": 81}
    for username, age in ages.items():
        user = users[username]
        assert compute_age(user.birth_date, today) == age, username
        profile = profiles[user.id]
        assert profile.need_manual_review == (1 if age in (17, 81) else 0), username

    # 无收入资产边界：9,999 与 10,000 都是无收入，金额分毫不差（FR-205）
    assert float(profiles[users["bound_poor9999"].id].total_assets) == 9999.0
    assert float(profiles[users["bound_poor10000"].id].total_assets) == 10000.0
    assert float(profiles[users["bound_poor9999"].id].annual_income) == 0.0

    # 风评有效期边界：昨天到期（过期）、今天到期（仍有效）
    expired = rows[users["bound_expired_y"].id]
    assert expired.valid_until == today - timedelta(days=1)
    assert expired.valid_until < today  # 过期判定：valid_until < CURDATE()
    valid = rows[users["bound_expired_t"].id]
    assert valid.valid_until == today  # 今天到期仍有效
    assert valid.assessment_date.replace(year=valid.assessment_date.year + 1) == valid.valid_until
    assert profiles[users["bound_expired_y"].id].assessment_valid_until == expired.valid_until

    # 无画像客户：有用户、有归属分配的依据（边界定义里给了顾问经理），但没有画像行
    assert users["bound_noprofile"].id not in profiles
    assert users["bound_noprofile"].id not in rows

    # 每位边界客户都分配了理财顾问和客户经理（无画像客户除外）
    for c in boundary_customers(today):
        if c["profile"] is None:
            continue
        profile = profiles[users[c["user"]["username"]].id]
        by_id = {u.id: u.username for u in users.values()}
        assert by_id[profile.advisor_id] in ("advisor_li", "advisor_zhou")
        assert by_id[profile.manager_id] in ("manager_sun", "manager_wu")


async def test_seed_assessments_idempotent(db_session):
    await seed_all(db_session)
    second = await seed_all(db_session)
    assert not second.changed, second.counts
    names = [c["user"]["username"] for c in all_customers(date.today()) if c["profile"] is not None]
    count = len((await db_session.scalars(
        select(FinRiskAssessment).join(SysUser, SysUser.id == FinRiskAssessment.customer_id)
        .where(SysUser.username.in_(names))
    )).all())
    assert count == 31  # 7 位样例 + 8 位有画像的边界客户 + 16 位普通客户，各 1 条
