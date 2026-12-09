"""画像服务（FR-201、FR-203、FR-204）：增删改查、Cache-Aside、标签合并、研判回写。

- 缓存：Redis Hash `profile:{customer_id}:v{profile_version}`，版本指针
  `profile:{customer_id}:current` 指向当前版本；TTL 7 天（PROFILE_CACHE_TTL_SECONDS），命中续期；
  每个 field 是一个响应字段的 JSON 字符串。读未命中查 MySQL 并回写；写操作先写库再删指针
  （FR-201）。版本进键名后，旧版本键即使还在也不会被读到，随 TTL 自然清理。
  Redis 故障时降级为直接查库，不影响正确性（与 perm_cache 同一口径）。
- 研判时机（架构 4.1）：画像创建、画像更新（相关字段或标签有变化）、风评提交，
  三处都在同一事务里重算并确定正式等级；年龄 < 18 或 > 80 时置 need_manual_review（FR-205 的标记部分）。
- 正式等级（OQ-25）：more_conservative(问卷等级, 研判等级)；没有问卷等级时只取研判，
  没有研判时只取问卷；两者不一致置 need_manual_review。
- 更新用乐观锁：UPDATE ... WHERE profile_version = ?，影响 0 行时重读重试（最多 3 次）。
- 画像创建的对象级授权：还没有画像行时 authorize 的 CustomerResource 判定查不到归属
  （对顾问、经理一律拒绝），但 API 2.5 要求顾问能创建。创建请求会写 advisor_id=操作顾问本人，
  即顾问只能创建"归属自己"的画像，创建后归属判定一致，所以创建不做对象级检查，
  只做角色级（profile.edit）。这是对象级规则对"创建"场景的必然解释，已在报告中说明。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_redis
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.mask import mask_bank_card, mask_id_card, mask_phone
from app.core.security.audit import audit
from app.core.security.principal import Principal
from app.model.entities import FinCustomerProfile, SysUser
from app.model.enums import CUSTOMER_RISK_NAMES, more_conservative, questionnaire_level
from app.service.judge import JudgeInput, JudgeResult, compute_age, judge, parse_experience_years
from app.service.profile_tags import (
    active_confidence_average,
    extract_tags,
    merge_conflict_log,
    merge_tags,
)

logger = logging.getLogger(__name__)

NO_PROFILE_MESSAGE = "请先完成风险测评"
_MAX_LOCK_RETRIES = 3

def _coerce_field(key: str, value: Any) -> Any:
    """金额字段转 Decimal（annual_income / total_assets），其余原样。"""
    if key in ("annual_income", "total_assets") and value is not None:
        return Decimal(str(value))
    return value


# PUT 可更新的画像字段（增量更新；risk_* / judge_* / need_manual_review 由系统维护，不接受输入）
UPDATABLE_FIELDS = {
    "investment_experience",
    "occupation",
    "annual_income_range",
    "annual_income",
    "total_assets",
    "asset_allocation",
    "product_preference",
}


# ---------------------------------------------------------------------------
# 缓存（Cache-Aside）
# ---------------------------------------------------------------------------
def profile_cache_key(customer_id: int, version: int | str) -> str:
    """版本化缓存键：画像版本进键名（FR-201）。版本变化后自然落到新键，旧键随 TTL 过期。"""
    return f"profile:{customer_id}:v{version}"


def profile_cache_pointer_key(customer_id: int) -> str:
    """当前缓存版本指针。读缓存先读指针，避免为了拿版本号回查 MySQL。"""
    return f"profile:{customer_id}:current"


def _json_default(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


async def cache_write(customer_id: int, payload: dict[str, Any]) -> None:
    """每个字段一个 hash field，值为 JSON 字符串（None 也序列化，区分"没有 field"）。"""
    version = payload.get("profile_version")
    if version is None:
        logger.warning("画像缓存写入跳过：payload 缺少 profile_version")
        return
    try:
        key = profile_cache_key(customer_id, version)
        r = get_redis()
        mapping = {k: json.dumps(v, ensure_ascii=False, default=_json_default) for k, v in payload.items()}
        ttl = get_settings().PROFILE_CACHE_TTL_SECONDS
        await r.hset(key, mapping=mapping)
        await r.expire(key, ttl)
        await r.set(profile_cache_pointer_key(customer_id), str(version), ex=ttl)
    except (RedisError, OSError) as exc:
        logger.warning("画像缓存写入失败，降级为仅查库: %s", type(exc).__name__)


async def cache_read(customer_id: int) -> dict[str, Any] | None:
    try:
        r = get_redis()
        pointer = profile_cache_pointer_key(customer_id)
        version = await r.get(pointer)
        if not version:
            return None
        key = profile_cache_key(customer_id, version)
        raw = await r.hgetall(key)
        if not raw:
            await r.delete(pointer)  # 指针指向的键已过期：清掉悬空指针，下次回源
            return None
        ttl = get_settings().PROFILE_CACHE_TTL_SECONDS
        await r.expire(key, ttl)  # 命中续期（FR-201）
        await r.expire(pointer, ttl)
        return {k: json.loads(v) for k, v in raw.items()}
    except (RedisError, OSError) as exc:
        logger.warning("画像缓存读取失败，降级为仅查库: %s", type(exc).__name__)
        return None


async def cache_delete(customer_id: int) -> None:
    try:
        # 删指针即失效；旧版本键不再被引用，靠 TTL 自然清理，避免 SCAN 全库删键。
        await get_redis().delete(profile_cache_pointer_key(customer_id))
    except (RedisError, OSError) as exc:
        logger.warning("画像缓存删除失败: %s", type(exc).__name__)


# ---------------------------------------------------------------------------
# 研判输入组装（由画像行 + 用户行）
# ---------------------------------------------------------------------------
def _active_tags(memory_units: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    return {u["tag"]: u for u in (memory_units or []) if u.get("status") == "active"}


def build_judge_input(profile: FinCustomerProfile, user: SysUser | None, on_date: date) -> JudgeInput:
    """从画像与用户行组装研判输入。表里没有的字段从 active 标签补充（口径见 judge.py docstring）。

    - education：表里没有学历列，取标签 education 的 content，没有则为 None（走保守默认）。
    - product_type / trade_frequency / annual_return_pct：同理取同名标签，没有走缺失默认。
    - emotional_deduction：标签 emotional_tendency 含"追高/FOMO/追涨杀跌"等关键词时 -2
      （对应张晓明的"偶有追高倾向"）；否则 0。行为分析本期不做。
    """
    tags = _active_tags(profile.memory_units)
    education = tags.get("education", {}).get("content")
    product_type = tags.get("product_type", {}).get("content")
    frequency = tags.get("trade_frequency", {}).get("content")
    annual_return = tags.get("annual_return_pct", {}).get("content")
    return_pct = None
    if annual_return is not None:
        try:
            return_pct = float(str(annual_return).replace("%", ""))
        except ValueError:
            return_pct = None
    emotional = 0
    tendency = tags.get("emotional_tendency", {}).get("content") or ""
    if any(k in tendency for k in ("追高", "FOMO", "追涨杀跌", "恐慌")):
        emotional = -2
    # 问卷等级：risk_score（OQ-02 分档）没有时取正式等级中"问卷一侧"已不可知，
    # 按缺失处理（questionnaire_part_score 走最低档，保守）
    q_level = questionnaire_level(profile.risk_score) if profile.risk_score is not None else None
    return JudgeInput(
        age=compute_age(user.birth_date if user else None, on_date),
        education=education,
        occupation=profile.occupation,
        annual_income=profile.annual_income,
        total_assets=profile.total_assets,
        experience_years=parse_experience_years(profile.investment_experience),
        product_type=product_type,
        trade_frequency=frequency,
        annual_return_pct=return_pct,
        risk_level_code=q_level,
        emotional_deduction=emotional,
        max_loss_tolerance=tags.get("max_loss_tolerance", {}).get("content"),
    )


def decide_formal_level(
    questionnaire_code: str | None, judge_result: JudgeResult | None
) -> tuple[str | None, bool]:
    """正式等级与复核标记（OQ-25）。返回 (等级代码, 是否等级不一致)。"""
    if judge_result is None:
        return questionnaire_code, False
    if questionnaire_code is None:
        return judge_result.level_code, False
    return more_conservative(questionnaire_code, judge_result.level_code), questionnaire_code != judge_result.level_code


def apply_judge(
    profile: FinCustomerProfile,
    user: SysUser | None,
    questionnaire_code: str | None,
    on_date: date,
) -> JudgeResult:
    """在画像行上重算研判并回写正式等级（同一事务的一部分，由调用方提交）。

    questionnaire_code 是"问卷一侧"的等级：优先按 risk_score 分档；risk_score 为空时
    视为没有问卷（返回的正式等级只取研判），与表设计 3.2 的规则一致。
    """
    result = judge(build_judge_input(profile, user, on_date))
    profile.judge_score = result.total_score
    profile.judge_level_code = result.level_code
    formal, mismatch = decide_formal_level(questionnaire_code, result)
    profile.risk_level_code = formal
    profile.risk_level = CUSTOMER_RISK_NAMES[formal] if formal else None
    profile.need_manual_review = 1 if (mismatch or result.age_fused) else 0
    return result


# ---------------------------------------------------------------------------
# 响应组装（缓存的就是这个结构）
# ---------------------------------------------------------------------------
def profile_payload(profile: FinCustomerProfile, user: SysUser | None, *, include_staff_fields: bool) -> dict[str, Any]:
    """画像响应结构（API 2.5）。PII 一律掩码（API 1.5：证件号、手机号、银行卡双方都掩码）。

    include_staff_fields=False（客户本人视图）时不含研判分和冲突记录。
    """
    active_units = [u for u in (profile.memory_units or []) if u.get("status") == "active"]
    payload: dict[str, Any] = {
        "customer_id": profile.customer_id,
        "real_name": user.real_name if user else None,
        "customer_level": user.customer_level if user else None,
        "id_card": mask_id_card(user.id_card) if user else None,
        "phone": mask_phone(user.phone) if user else None,
        "bank_card": mask_bank_card(user.bank_card) if user else None,
        "risk_level": profile.risk_level,
        "risk_level_code": profile.risk_level_code,
        "risk_score": profile.risk_score,
        "assessment_valid_until": (
            profile.assessment_valid_until.isoformat() if profile.assessment_valid_until else None
        ),
        "need_manual_review": bool(profile.need_manual_review),
        "investment_experience": profile.investment_experience,
        "occupation": profile.occupation,
        "annual_income_range": profile.annual_income_range,
        "annual_income": str(profile.annual_income) if profile.annual_income is not None else None,
        "total_assets": str(profile.total_assets) if profile.total_assets is not None else None,
        "asset_allocation": profile.asset_allocation,
        "product_preference": profile.product_preference,
        "confidence_score": str(profile.confidence_score) if profile.confidence_score is not None else None,
        "tags": [
            {"tag": u["tag"], "value": u["content"], "source": u["source"], "confidence": u["confidence"]}
            for u in active_units
        ],
        "profile_version": profile.profile_version,
    }
    if include_staff_fields:
        payload["judge_score"] = profile.judge_score
        payload["judge_level_code"] = profile.judge_level_code
        payload["tag_conflicts"] = profile.tag_conflicts or []
    return payload


def customer_view(payload: dict[str, Any]) -> dict[str, Any]:
    """客户本人视图：去掉研判分和冲突记录。"""
    return {k: v for k, v in payload.items() if k not in ("judge_score", "judge_level_code", "tag_conflicts")}


# ---------------------------------------------------------------------------
# 查询（Cache-Aside）
# ---------------------------------------------------------------------------
async def get_profile_row(db: AsyncSession, customer_id: int) -> FinCustomerProfile | None:
    return (
        await db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id))
    ).first()


async def read_profile(db: AsyncSession, customer_id: int) -> tuple[FinCustomerProfile, SysUser | None]:
    """查画像行；没有画像抛 404（FR-808：两种空画像情况都是"需先做风评"）。"""
    profile = await get_profile_row(db, customer_id)
    if profile is None or profile.risk_level_code is None:
        raise NotFoundError(NO_PROFILE_MESSAGE)
    user = await db.get(SysUser, customer_id)
    return profile, user


async def get_profile_cached(db: AsyncSession, customer_id: int, *, include_staff_fields: bool) -> dict[str, Any]:
    """Cache-Aside 读。缓存命中时续期；未命中查库并回写缓存。

    缓存里存的是员工视图（全集）；客户视图从缓存结构中过滤，不另存一份。
    没有画像的行不缓存（404 不缓存，避免挡住刚创建的画像——创建已删缓存，双保险）。
    """
    cached = await cache_read(customer_id)
    if cached is not None:
        return cached if include_staff_fields else customer_view(cached)
    profile, user = await read_profile(db, customer_id)
    staff_payload = profile_payload(profile, user, include_staff_fields=True)
    await cache_write(customer_id, staff_payload)
    return staff_payload if include_staff_fields else customer_view(staff_payload)


# ---------------------------------------------------------------------------
# 创建
# ---------------------------------------------------------------------------
async def create_profile(
    db: AsyncSession,
    principal: Principal,
    *,
    customer_id: int,
    fields: dict[str, Any] | None,
    dialogue_text: str | None,
    today: date | None = None,
) -> dict[str, Any]:
    """创建画像（理财顾问，profile.edit）。画像已存在返回 400；带 dialogue_text 时触发标签抽取。"""
    today = today or datetime.now(UTC).astimezone().date()
    user = await db.get(SysUser, customer_id)
    if user is None or user.user_type != "CUSTOMER":
        raise NotFoundError("客户不存在")
    if await get_profile_row(db, customer_id) is not None:
        raise BadRequestError("画像已存在")

    profile = FinCustomerProfile(customer_id=customer_id, advisor_id=principal.user_id)
    for key, value in (fields or {}).items():
        if key in UPDATABLE_FIELDS:
            setattr(profile, key, _coerce_field(key, value))
    db.add(profile)
    await db.flush()

    extracted = await extract_tags(dialogue_text) if dialogue_text else []
    if extracted:
        merged = merge_tags(
            [],
            [
                {
                    "tag": t.tag,
                    "content": t.value,
                    "source": t.source,
                    "evidence": t.evidence,
                    "info_type": getattr(t, "info_type", "客观事实"),
                }
                for t in extracted
            ],
        )
        profile.memory_units = merged.memory_units
        profile.tag_conflicts = merged.conflicts_added
        profile.confidence_score = active_confidence_average(merged.memory_units)

    apply_judge(profile, user, questionnaire_code=None, on_date=today)
    await db.commit()
    await cache_delete(customer_id)

    audit(
        "profile_update",
        action="create",
        operator_id=principal.user_id,
        customer_id=customer_id,
        tag_count=len(extracted),
    )
    return {
        "customer_id": customer_id,
        "profile_version": profile.profile_version,
        "extracted_tags": [
            {"tag": t.tag, "value": t.value, "source": t.source, "confidence": t.confidence, "evidence": t.evidence}
            for t in extracted
        ],
    }


# ---------------------------------------------------------------------------
# 更新（乐观锁 + 标签合并）
# ---------------------------------------------------------------------------
async def update_profile(
    db: AsyncSession,
    principal: Principal,
    *,
    customer_id: int,
    fields: dict[str, Any] | None,
    tags: list[dict[str, Any]] | None,
    dialogue_text: str | None,
    today: date | None = None,
) -> dict[str, Any]:
    """增量更新字段和标签。先写库再删缓存（FR-201）；乐观锁冲突时重读重试。"""
    today = today or datetime.now(UTC).astimezone().date()
    user = await db.get(SysUser, customer_id)

    extracted = await extract_tags(dialogue_text) if dialogue_text else []
    incoming: list[dict[str, Any]] = [
        {
            "tag": t.tag,
            "content": t.value,
            "source": t.source,
            "evidence": t.evidence,
            "info_type": getattr(t, "info_type", "客观事实"),
        }
        for t in extracted
    ]
    for t in tags or []:
        if not t.get("tag") or not t.get("content") or not t.get("source"):
            raise BadRequestError("标签必须包含 tag、content、source")
        incoming.append(
            {
                "tag": t["tag"],
                "content": t["content"],
                "source": t["source"],
                "evidence": t.get("evidence", ""),
                "info_type": t.get("info_type", "客观事实"),
            }
        )

    last_merge = None
    version = 0
    for _attempt in range(_MAX_LOCK_RETRIES):
        # populate_existing：重试时必须拿到库里最新行，不能用身份映射里的旧对象。
        # ORM 对象上的改动只在内存里（autoflush=False 且不显式 flush），
        # 落库只走下面带版本条件的 UPDATE，所以重试不需要回滚会话。
        profile = (
            await db.scalars(
                select(FinCustomerProfile)
                .where(FinCustomerProfile.customer_id == customer_id)
                .execution_options(populate_existing=True)
            )
        ).first()
        if profile is None:
            raise NotFoundError(NO_PROFILE_MESSAGE)

        values: dict[str, Any] = {}
        for key, value in (fields or {}).items():
            if key in UPDATABLE_FIELDS:
                values[key] = _coerce_field(key, value)

        last_merge = merge_tags(list(profile.memory_units or []), incoming) if incoming else None
        memory_units = last_merge.memory_units if last_merge else list(profile.memory_units or [])
        if last_merge:
            tag_conflicts = merge_conflict_log(profile.tag_conflicts or [], last_merge.conflicts_added)
        else:
            tag_conflicts = list(profile.tag_conflicts or [])
        confidence = active_confidence_average(memory_units)
        version = int(profile.profile_version)

        # 先更新 ORM 对象，用于重算研判与正式等级
        for key, value in values.items():
            setattr(profile, key, value)
        profile.memory_units = memory_units
        profile.tag_conflicts = tag_conflicts
        profile.confidence_score = confidence
        q_code = questionnaire_level(profile.risk_score) if profile.risk_score is not None else None
        apply_judge(profile, user, questionnaire_code=q_code, on_date=today)

        # 乐观锁写回：UPDATE ... WHERE id AND profile_version（表设计 3.2）
        stmt = (
            update(FinCustomerProfile)
            .where(FinCustomerProfile.id == profile.id, FinCustomerProfile.profile_version == version)
            .values(
                profile_version=version + 1,
                memory_units=memory_units,
                tag_conflicts=tag_conflicts,
                confidence_score=confidence,
                judge_score=profile.judge_score,
                judge_level_code=profile.judge_level_code,
                risk_level=profile.risk_level,
                risk_level_code=profile.risk_level_code,
                need_manual_review=profile.need_manual_review,
                **{key: values[key] for key in values},
            )
        )
        result = await db.execute(stmt)
        if result.rowcount == 1:
            await db.commit()
            break
        # rowcount=0：版本被别人抢先改了，重读最新行重试（populate_existing 保证不用旧对象）
    else:
        raise BadRequestError("画像正在被其他人更新，请稍后重试")

    await cache_delete(customer_id)
    audit(
        "profile_update",
        action="update",
        operator_id=principal.user_id,
        customer_id=customer_id,
        applied=len(last_merge.applied) if last_merge else 0,
        rejected=len(last_merge.rejected) if last_merge else 0,
    )
    return {
        "profile_version": version + 1,
        "applied": last_merge.applied if last_merge else [],
        "rejected": last_merge.rejected if last_merge else [],
        "conflicts": last_merge.conflicts_added if last_merge else [],
    }
