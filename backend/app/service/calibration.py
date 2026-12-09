"""周期校准（FR-706，架构 4.7 run_weekly_maintenance 的置信度部分，API 2.11）。

每周日 03:00（Asia/Shanghai）跑一次全量重算，另有手动接口 POST /api/admin/recalculate-confidence，
两者共用一把 Redis 锁（SET NX PX），同时只能运行一次；运行中再触发返回"重算正在进行"（接口侧 400）。

每次重算对每个画像的 memory_units：
- 置信度按 confidence.base_confidence 重算：计龄 age_days 按 create_time 到今天（OQ-23），
  证据数、冲突数取单元上的计数值；status 为 deleted 的不参与（本期也不用 deleted）。
- active 且 valid_until 早于今天的单元标记为 archived（"已过期"，FR-706、表设计 3.2.1）；
  过期当天不算过期（早于今天才过期）。
- active 且创建超过 180 天、重算后置信度低于 0.4 的单元标记为 archived
  （"低置信度超180天"）。归档只改 status 并补 archive_reason / archived_at，
  单元仍留在 memory_units JSON 里，不建独立归档表、不删除数据。
- 画像的 confidence_score 按表设计 3.2 重算：active 标签 confidence 的算术平均，保留两位小数。

不做完整遗忘周期（FR-707 的遗忘与矛盾检测仍不做），只做 180 天低置信度归档；
不做乐观锁重试：重算只改 confidence、status、update_time 与
confidence_score，与并发标签写入的冲突代价是按旧标签重算一次，下周校准会修正。

Redis 故障时降级为无锁执行（记日志）：重算本身幂等，偶发并发只是重复算同样的值；
锁不可用不应让每周校准永远不跑。手动接口在 Redis 不可用时同样放行。
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, date, datetime
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_redis, get_sessionmaker
from app.model.entities import FinCustomerProfile
from app.service.confidence import base_confidence, base_confidence_detail, unit_age_days

logger = logging.getLogger("app.calibration")

JOB_ID = "confidence_calibration"
LOCK_KEY = "admin:recalc_confidence:lock"
LOCK_TTL_MS = 10 * 60 * 1000  # 10 分钟：全量重算的最坏耗时上限，防死锁
LOCK_NOT_HELD = "重算正在进行"

# 低置信度归档（报告第 22 项）：超过 180 天且重算后 confidence < 0.4 的 active 单元归档。
LOW_CONFIDENCE_ARCHIVE_DAYS = 180
LOW_CONFIDENCE_THRESHOLD = 0.4
ARCHIVE_REASON_EXPIRED = "已过期"
ARCHIVE_REASON_LOW_CONFIDENCE = "低置信度超180天"

_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def recalculate_units(
    memory_units: list[dict[str, Any]] | None, *, today: date, now_iso: str
) -> tuple[list[dict[str, Any]], int, int, int]:
    """重算一组记忆单元的置信度并标记归档。

    返回 (新列表, 重算条数, 新归档条数, 其中低置信度归档条数)。新归档条数包含
    valid_until 过期和"超过 180 天且低置信度"两类，避免调用方漏算。

    纯函数：不改传入的单元对象，便于测试与复用。
    """
    out: list[dict[str, Any]] = []
    recalculated = 0
    expired = 0
    low_confidence_archived = 0
    now_dt = datetime.now(UTC).astimezone()
    for unit in memory_units or []:
        if not isinstance(unit, dict) or unit.get("status") == "deleted":
            out.append(unit)
            continue
        new_unit = dict(unit)
        age_days = unit_age_days(unit, now=now_dt)
        new_unit["confidence"] = round(
            base_confidence(
                str(unit.get("source", "默认值")),
                age_days=age_days,
                evidence_count=int(unit.get("evidence_count") or 0),
                conflict_count=int(unit.get("conflict_count") or 0),
            ),
            4,
        )
        # 计算过程明细随单元落库（需求 §6.4.1 calc_detail 出参，OQ-52）：
        # 重算是唯一重算置信分的入口，明细与分数同源，审计"分数怎么来的"不用重算。
        detail = base_confidence_detail(
            str(unit.get("source", "默认值")),
            age_days=age_days,
            evidence_count=int(unit.get("evidence_count") or 0),
            conflict_count=int(unit.get("conflict_count") or 0),
        )["calc_detail"]
        new_unit["calc_detail"] = detail
        recalculated += 1
        if unit.get("status") == "active":
            valid_until = _parse_date(unit.get("valid_until"))
            if valid_until is not None and valid_until < today:
                new_unit["status"] = "archived"  # valid_until 早于今天 → 已过期（FR-706）
                new_unit["archive_reason"] = ARCHIVE_REASON_EXPIRED
                new_unit["archived_at"] = now_iso
                expired += 1
            elif age_days > LOW_CONFIDENCE_ARCHIVE_DAYS and float(new_unit["confidence"]) < LOW_CONFIDENCE_THRESHOLD:
                new_unit["status"] = "archived"
                new_unit["archive_reason"] = ARCHIVE_REASON_LOW_CONFIDENCE
                new_unit["archived_at"] = now_iso
                expired += 1
                low_confidence_archived += 1
        new_unit["update_time"] = now_iso
        out.append(new_unit)
    return out, recalculated, expired, low_confidence_archived


async def recalculate_all(db: AsyncSession, *, today: date | None = None) -> dict[str, int]:
    """全量重算所有画像的记忆单元置信度，提交一次。

    返回 {recalculated, expired, low_confidence_archived, duration_ms}；
    expired 含 valid_until 过期与低置信度超 180 天两类。
    """
    started = time.perf_counter()
    today = today or datetime.now(UTC).astimezone().date()
    now_iso = datetime.now(UTC).astimezone().isoformat(timespec="seconds")
    total_recalculated = 0
    total_expired = 0
    total_low_confidence_archived = 0
    profiles = (await db.scalars(select(FinCustomerProfile).order_by(FinCustomerProfile.id))).all()
    for profile in profiles:
        units = list(profile.memory_units or [])
        if not units:
            continue
        new_units, recalculated, expired, low_confidence_archived = recalculate_units(
            units, today=today, now_iso=now_iso
        )
        profile.memory_units = new_units  # 整体替换，JSON 列才能感知变化
        total_recalculated += recalculated
        total_expired += expired
        total_low_confidence_archived += low_confidence_archived
        actives = [u for u in new_units if isinstance(u, dict) and u.get("status") == "active"]
        if actives:
            avg = sum(float(u.get("confidence") or 0) for u in actives) / len(actives)
            profile.confidence_score = round(avg, 2)  # 表设计 3.2：算术平均，两位小数
        else:
            profile.confidence_score = None
    await db.commit()
    return {
        "recalculated": total_recalculated,
        "expired": total_expired,
        "low_confidence_archived": total_low_confidence_archived,
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


# ---------------------------------------------------------------------------
# Redis 锁（定时任务与手动接口共用）
# ---------------------------------------------------------------------------
async def acquire_lock() -> str | None:
    """尝试取锁，返回持锁令牌；已被占用返回 None。Redis 故障抛 RedisError/OSError，由调用方决定降级。"""
    token = uuid.uuid4().hex
    ok = await get_redis().set(LOCK_KEY, token, nx=True, px=LOCK_TTL_MS)
    return token if ok else None


async def release_lock(token: str) -> None:
    """按令牌释放（Lua 保证只删自己加的锁）。释放失败只记日志，锁有 TTL 兜底。"""
    try:
        await get_redis().eval(_RELEASE_LUA, 1, LOCK_KEY, token)  # noqa: S307 - 固定脚本，参数化传值
    except (RedisError, OSError) as exc:
        logger.warning("置信度重算锁释放失败（TTL 兜底）: %s", type(exc).__name__)


async def recalculate_with_lock(db: AsyncSession) -> dict[str, int] | None:
    """持锁重算。锁被占用返回 None；Redis 故障降级为无锁执行。"""
    try:
        token = await acquire_lock()
    except (RedisError, OSError) as exc:
        logger.warning("置信度重算锁不可用，降级为无锁执行: %s", type(exc).__name__)
        return await recalculate_all(db)
    if token is None:
        return None
    try:
        return await recalculate_all(db)
    finally:
        await release_lock(token)


# ---------------------------------------------------------------------------
# 定时任务：每周日 03:00（APScheduler，写法照 share_confirm.py）
# ---------------------------------------------------------------------------
async def calibration_job() -> None:
    """APScheduler 调用的入口：自己开会话。锁被占用时跳过本轮（下周再跑），不算异常。"""
    try:
        async with get_sessionmaker()() as db:
            result = await recalculate_with_lock(db)
        if result is None:
            logger.info("置信度周期校准跳过：重算正在进行")
        else:
            logger.info("置信度周期校准完成: %s", result)
    except Exception:  # noqa: BLE001 - 定时任务不能因异常退出
        logger.exception("置信度周期校准任务异常")


def start_calibration_scheduler():
    """在 lifespan 里调用。每周日 03:00（Asia/Shanghai）跑 confidence_calibration。"""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from apscheduler.triggers.cron import CronTrigger

    scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
    scheduler.add_job(
        calibration_job,
        CronTrigger(day_of_week="sun", hour=3, minute=0, timezone="Asia/Shanghai"),
        id=JOB_ID,
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.start()
    logger.info("置信度周期校准任务已启动，每周日 03:00 执行")
    return scheduler


def stop_calibration_scheduler(scheduler) -> None:
    if scheduler is not None:
        scheduler.shutdown(wait=False)
