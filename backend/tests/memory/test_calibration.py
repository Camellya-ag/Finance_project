# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""周期校准与手动触发接口（FR-706，API 2.11）：重算条数与过期条数、
valid_until 早于今天的标记为已过期（archived）；锁被占时手动接口 400；非管理员 403。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.service.calibration import LOCK_KEY, recalculate_all, recalculate_with_lock
from app.service.profile import get_profile_row
from app.service.profile_tags import new_memory_unit
from tests.conftest import login

pytestmark = pytest.mark.db


def _iso(days_ago: int) -> str:
    return (datetime.now(UTC).astimezone() - timedelta(days=days_ago)).isoformat(timespec="seconds")


def _date_in(days: int) -> str:
    return (datetime.now(UTC).astimezone() + timedelta(days=days)).date().isoformat()


def _unit(tag: str, *, source: str = "AI对话提取", evidence_count: int = 0, conflict_count: int = 0, age_days: int = 0, valid_days: int = 365, status: str = "active") -> dict:
    """造一个创建时间在 age_days 天前的记忆单元。"""
    unit = new_memory_unit(tag=tag, content=f"{tag}的值", source=source, evidence="原话" if evidence_count else "", now=_iso(age_days))
    unit["evidence_count"] = evidence_count
    unit["conflict_count"] = conflict_count
    unit["valid_until"] = _date_in(valid_days)
    unit["status"] = status
    return unit


async def test_recalculate_updates_confidence_and_counts(db_session, world):
    """重算：每条非 deleted 单元都按 create_time 到今天重算置信度，返回重算条数。"""
    profile = await get_profile_row(db_session, world.users["cust1"].id)
    # 示例第 5 行的参数：AI对话提取、365 天、证据 4、冲突 1 → 0.56
    unit = _unit("risk_preference", evidence_count=4, conflict_count=1, age_days=365)
    unit["confidence"] = 0.6  # 写入时的初始值，重算后应被覆盖
    profile.memory_units = [unit]
    await db_session.flush()

    result = await recalculate_all(db_session)
    assert result["recalculated"] >= 1
    assert result["expired"] == 0
    assert result["duration_ms"] >= 0

    await db_session.refresh(profile)
    assert profile.memory_units[0]["confidence"] == pytest.approx(0.56, abs=0.01)
    # confidence_score：active 标签 confidence 的算术平均，两位小数（表设计 3.2）
    assert float(profile.confidence_score) == pytest.approx(round(profile.memory_units[0]["confidence"], 2), abs=0.01)
    # calc_detail（需求 §6.4.1，OQ-52）：重算后明细随单元落库，与分数同源
    detail = profile.memory_units[0]["calc_detail"]
    assert detail["source"] == "AI对话提取" and detail["source_initial"] == 0.6
    assert detail["gain"] == pytest.approx(0.2) and detail["penalty"] == pytest.approx(0.1)
    assert detail["age_days"] == pytest.approx(365, abs=1)
    assert detail["decay"] == pytest.approx(0.8, abs=0.01)


async def test_expired_units_marked_archived(db_session, world):
    """valid_until 早于今天的 active 单元标记为 archived（已过期，FR-706）；
    过期当天不算过期；demoted 的不再改状态。"""
    today = datetime.now(UTC).astimezone().date()
    profile = await get_profile_row(db_session, world.users["cust1"].id)
    expired_unit = _unit("risk_preference", valid_days=-1)  # 昨天过期 → archived
    edge_unit = _unit("investment_goal", valid_days=0)  # 今天到期 → 不算过期
    demoted_unit = _unit("income_level", valid_days=-10, status="demoted")  # 已 demoted，不动
    profile.memory_units = [expired_unit, edge_unit, demoted_unit]
    await db_session.flush()

    result = await recalculate_all(db_session, today=today)
    assert result["expired"] == 1

    await db_session.refresh(profile)
    by_tag = {u["tag"]: u for u in profile.memory_units}
    assert by_tag["risk_preference"]["status"] == "archived"
    assert by_tag["investment_goal"]["status"] == "active"
    assert by_tag["income_level"]["status"] == "demoted"
    # 过期后没有 active 标签的收入/目标仍在，confidence_score 只算 active 的平均
    actives = [u for u in profile.memory_units if u["status"] == "active"]
    expected = round(sum(u["confidence"] for u in actives) / len(actives), 2)
    assert float(profile.confidence_score) == pytest.approx(expected, abs=0.001)


async def test_low_confidence_units_over_180_days_archived(db_session, world):
    """超过 180 天且重算后 confidence < 0.4 的 active 单元归档；边界当天与高置信不归档。"""
    profile = await get_profile_row(db_session, world.users["cust1"].id)
    low_old = _unit("income_level", source="默认值", age_days=181)  # 0.2 × 衰减 ≈ 0.18
    edge = _unit("investment_goal", source="默认值", age_days=180)  # 恰好 180 天不算"超过"
    high_old = _unit("risk_preference", source="AI对话提取", evidence_count=6, age_days=181)  # ≈ 0.81
    already = _unit("product_preference", source="默认值", age_days=200, status="archived")
    profile.memory_units = [low_old, edge, high_old, already]
    await db_session.flush()

    result = await recalculate_all(db_session)
    assert result["low_confidence_archived"] == 1
    assert result["expired"] == 1

    await db_session.refresh(profile)
    by_tag = {u["tag"]: u for u in profile.memory_units}
    assert by_tag["income_level"]["status"] == "archived"
    assert by_tag["income_level"]["archive_reason"] == "低置信度超180天"
    assert by_tag["income_level"]["archived_at"]
    assert by_tag["investment_goal"]["status"] == "active"  # 恰好 180 天，不算超过
    assert by_tag["risk_preference"]["status"] == "active"  # 高置信不归档
    assert by_tag["product_preference"]["status"] == "archived"  # 已归档不重复计数
    assert "archive_reason" not in by_tag["product_preference"] or by_tag["product_preference"]["archive_reason"] is None


async def test_confidence_calc_detail_matches_score_after_merge_and_recalculate(db_session, world):
    """第 21 项：新单元经 merge 写入后重算，calc_detail 与 confidence 同源可复算。"""
    from app.service.calibration import recalculate_units
    from app.service.confidence import base_confidence

    profile = await get_profile_row(db_session, world.users["cust1"].id)
    unit = _unit("risk_preference", source="AI对话提取", evidence_count=2, conflict_count=1, age_days=30)
    profile.memory_units = [unit]
    await db_session.flush()

    today = datetime.now(UTC).astimezone().date()
    new_units, recalculated, expired, low_conf = recalculate_units(
        profile.memory_units, today=today, now_iso=datetime.now(UTC).astimezone().isoformat(timespec="seconds")
    )
    assert recalculated == 1 and expired == 0 and low_conf == 0
    detail = new_units[0]["calc_detail"]
    expected = round(
        base_confidence(
            detail["source"],
            age_days=detail["age_days"],
            evidence_count=detail["evidence_count"],
            conflict_count=detail["conflict_count"],
        ),
        4,
    )
    assert new_units[0]["confidence"] == pytest.approx(expected, abs=1e-6)
    assert detail["source_initial"] == pytest.approx(0.6)
    assert detail["gain"] == pytest.approx(0.1)
    assert detail["penalty"] == pytest.approx(0.1)
    assert detail["decay"] == pytest.approx(1 - detail["age_days"] / 365 * 0.2, abs=1e-6)


async def test_lock_held_returns_none(db_session, world, memory_redis):
    """锁被占时重算返回 None（接口侧转成 400"重算正在进行"）。"""
    await memory_redis.set(LOCK_KEY, "someone-else", px=60_000)
    assert await recalculate_with_lock(db_session) is None


async def test_lock_released_after_run(db_session, world, memory_redis):
    """正常跑完释放锁，可以紧接着再跑一次。"""
    first = await recalculate_with_lock(db_session)
    assert first is not None
    assert await memory_redis.get(LOCK_KEY) is None
    second = await recalculate_with_lock(db_session)
    assert second is not None


# ---------------------------------------------------------------------------
# 手动接口 POST /api/admin/recalculate-confidence
# ---------------------------------------------------------------------------
async def test_manual_recalculate_as_admin(client, world, memory_redis):
    h = {"Authorization": f"Bearer {await login(client, 't_admin')}"}
    resp = await client.post("/api/admin/recalculate-confidence", headers=h)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert set(data) >= {"recalculated", "expired", "duration_ms"}
    assert all(isinstance(data[k], int) for k in ("recalculated", "expired", "duration_ms"))


async def test_manual_recalculate_non_admin_forbidden(client, world, memory_redis):
    for key in ("cust1", "advisor1", "risk"):
        h = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
        resp = await client.post("/api/admin/recalculate-confidence", headers=h)
        assert resp.status_code == 403, (key, resp.text)


async def test_manual_recalculate_returns_400_when_locked(client, world, memory_redis):
    await memory_redis.set(LOCK_KEY, "someone-else", px=60_000)
    h = {"Authorization": f"Bearer {await login(client, 't_admin')}"}
    resp = await client.post("/api/admin/recalculate-confidence", headers=h)
    assert resp.status_code == 400, resp.text
    assert "重算正在进行" in resp.json()["message"]
