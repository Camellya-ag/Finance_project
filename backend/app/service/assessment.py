"""风评服务（FR-206、FR-207）：问卷、提交、历史。

- 问卷：`config_data/questionnaire.yaml`，版本 v1。对外返回题目与选项，不返回分值（API 2.5）。
- 提交：校验 16 题完整、题号不重复、选项在 A–D、版本为当前版本；request_id 幂等
  （唯一键 uk_request，重复提交返回第一次的结果，不新增记录）。
- 同一事务：写 fin_risk_assessment + 回写画像（risk_score、assessment_valid_until、
  重跑研判、正式等级取更保守、need_manual_review、profile_version + 1）。提交后删缓存。
- 客户没有画像行时自动创建（评级必须落在画像上，空画像客户提交风评是 FR-808 的正常路径）。
- valid_until = 评估日 + 1 年（表设计 3.6，手写闰年处理，不引第三方依赖）。
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import BACKEND_ROOT
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.security.audit import audit
from app.core.security.principal import Principal
from app.model.entities import FinCustomerProfile, FinRiskAssessment, SysUser
from app.model.enums import CUSTOMER_RISK_NAMES, questionnaire_level
from app.service.judge import compute_age
from app.service.profile import apply_judge, cache_delete, get_profile_row

logger = logging.getLogger(__name__)

QUESTIONNAIRE_FILE = BACKEND_ROOT / "app" / "config_data" / "questionnaire.yaml"
QUESTION_COUNT = 16
_OPTION_KEYS = ("A", "B", "C", "D")

_questionnaire_cache: dict[str, Any] | None = None


def load_questionnaire() -> dict[str, Any]:
    """读取问卷配置（进程内缓存）。"""
    global _questionnaire_cache
    if _questionnaire_cache is None:
        cfg = yaml.safe_load(QUESTIONNAIRE_FILE.read_text(encoding="utf-8"))
        if len(cfg["questions"]) != QUESTION_COUNT:
            raise RuntimeError(f"问卷必须是 {QUESTION_COUNT} 题")
        for q in cfg["questions"]:
            if sorted(o["key"] for o in q["options"]) != list(_OPTION_KEYS):
                raise RuntimeError(f"第 {q['q']} 题的选项必须是 A–D")
        _questionnaire_cache = cfg
    return _questionnaire_cache


def questionnaire_public() -> dict[str, Any]:
    """对外结构：题目与选项，不含分值（API 2.5）。"""
    cfg = load_questionnaire()
    return {
        "questionnaire_version": cfg["version"],
        "questions": [
            {
                "q": q["q"],
                "title": q["title"],
                "dimension": q["dimension"],
                "options": [{"key": o["key"], "text": o["text"]} for o in q["options"]],
            }
            for q in cfg["questions"]
        ],
    }


def _score_map() -> dict[int, dict[str, int]]:
    return {q["q"]: {o["key"]: o["score"] for o in q["options"]} for q in load_questionnaire()["questions"]}


def score_answers(answers: list[dict[str, Any]]) -> int:
    """按 v1 分值表计算总分。answers 格式 [{"q": 1, "a": "B"}, ...]。"""
    scores = _score_map()
    return sum(scores[item["q"]][item["a"]] for item in answers)


def answers_for_total(target: int) -> list[dict[str, str]]:
    """反解一组恰好得到 target 分的答案（种子数据用，DP 子集和，确定性取第一组解）。"""
    options = [q["options"] for q in load_questionnaire()["questions"]]
    dp: dict[int, tuple[str, ...]] = {0: ()}
    for idx, opts in enumerate(options):
        ndp: dict[int, tuple[str, ...]] = {}
        for total, path in dp.items():
            for opt in opts:
                new_total = total + opt["score"]
                if new_total not in ndp:
                    ndp[new_total] = (*path, opt["key"])
        dp = ndp
    if target not in dp:
        raise ValueError(f"问卷无法凑出 {target} 分")
    return [{"q": i + 1, "a": key} for i, key in enumerate(dp[target])]


def validate_answers(answers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """校验：恰好 16 项、题号 1–16 不重复、选项在 A–D（FR-206/207，违反返回 400）。"""
    if not isinstance(answers, list) or len(answers) != QUESTION_COUNT:
        raise BadRequestError(f"问卷必须答满 {QUESTION_COUNT} 题")
    seen: set[int] = set()
    out = []
    for item in answers:
        if not isinstance(item, dict):
            raise BadRequestError("答案格式错误")
        q, a = item.get("q"), item.get("a")
        if not isinstance(q, int) or not 1 <= q <= QUESTION_COUNT:
            raise BadRequestError("题号必须在 1–16 之间")
        if q in seen:
            raise BadRequestError("题号重复")
        if not isinstance(a, str) or a not in _OPTION_KEYS:
            raise BadRequestError("选项必须在 A–D 之间")
        seen.add(q)
        out.append({"q": q, "a": a})
    return out


def plus_one_year(day: date) -> date:
    """评估日 + 1 年。2 月 29 日顺延到次年 2 月 28 日。"""
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return day.replace(year=day.year + 1, month=2, day=28)


def assessment_payload(row: FinRiskAssessment, profile: FinCustomerProfile | None) -> dict[str, Any]:
    """提交与幂等重放的返回结构（API 2.5）。"""
    return {
        "assessment_id": row.id,
        "total_score": row.total_score,
        "risk_level": row.risk_level,
        "risk_level_code": row.risk_level_code,
        "valid_until": row.valid_until.isoformat(),
        "formal_risk_level_code": profile.risk_level_code if profile else row.risk_level_code,
        "need_manual_review": bool(profile.need_manual_review) if profile else False,
    }


async def submit_assessment(
    db: AsyncSession,
    principal: Principal,
    *,
    customer_id: int,
    request_id: str,
    questionnaire_version: str,
    answers: list[dict[str, Any]],
    today: date | None = None,
) -> dict[str, Any]:
    """提交风评。同一 request_id 再次提交返回第一次的结果（FR-207）。

    权限（对象级）在路由层用 authorize + CustomerResource 完成；
    assessor_type：客户自评为 AI评估，员工提交为 人工评估（operator_id 记员工编号）。
    """
    today = today or datetime.now(UTC).astimezone().date()
    cfg = load_questionnaire()
    if questionnaire_version != cfg["version"]:
        raise BadRequestError(f"问卷版本不匹配，当前版本为 {cfg['version']}")
    normalized = validate_answers(answers)

    user = await db.get(SysUser, customer_id)
    if user is None or user.user_type != "CUSTOMER":
        raise NotFoundError("客户不存在")

    # 幂等：同一 request_id 返回第一次的结果，不新增记录
    existing = (
        await db.scalars(select(FinRiskAssessment).where(FinRiskAssessment.request_id == request_id))
    ).first()
    if existing is not None:
        if existing.customer_id != customer_id:
            # request_id 是全局唯一键：被别的客户用过时不能返回别人的结果，按参数错误处理
            raise BadRequestError("request_id 已被使用")
        profile = await get_profile_row(db, existing.customer_id)
        return assessment_payload(existing, profile)

    total = score_answers(normalized)
    level_code = questionnaire_level(total)
    valid_until = plus_one_year(today)
    is_self = principal.is_customer and principal.customer_id == customer_id

    # 同一事务：写风评 + 回写画像（没有画像行时自动创建，FR-808 的空画像客户可以提交风评）
    row = FinRiskAssessment(
        request_id=request_id,
        customer_id=customer_id,
        assessment_date=today,
        questionnaire_version=questionnaire_version,
        total_score=total,
        risk_level=CUSTOMER_RISK_NAMES[level_code],
        risk_level_code=level_code,
        answers=normalized,
        assessor_type="AI评估" if is_self else "人工评估",
        operator_id=None if is_self else principal.user_id,
        valid_until=valid_until,
    )
    db.add(row)

    profile = await get_profile_row(db, customer_id)
    if profile is None:
        profile = FinCustomerProfile(customer_id=customer_id)
        db.add(profile)
        await db.flush()
    profile.risk_score = total
    profile.assessment_valid_until = valid_until
    apply_judge(profile, user, questionnaire_code=level_code, on_date=today)
    profile.profile_version = int(profile.profile_version) + 1

    await db.flush()
    await db.commit()
    await cache_delete(customer_id)  # FR-207：提交后使缓存失效

    audit(
        "profile_update",
        action="assessment_submit",
        operator_id=principal.user_id,
        customer_id=customer_id,
        assessment_id=row.id,
        total_score=total,
        risk_level_code=level_code,
        age=compute_age(user.birth_date, today),
    )
    return assessment_payload(row, profile)


async def assessment_history(db: AsyncSession, customer_id: int) -> list[dict[str, Any]]:
    """风评历史，按评估日期倒序。"""
    rows = (
        await db.scalars(
            select(FinRiskAssessment)
            .where(FinRiskAssessment.customer_id == customer_id)
            .order_by(FinRiskAssessment.assessment_date.desc(), FinRiskAssessment.id.desc())
        )
    ).all()
    return [
        {
            "assessment_id": r.id,
            "request_id": r.request_id,
            "assessment_date": r.assessment_date.isoformat(),
            "questionnaire_version": r.questionnaire_version,
            "total_score": r.total_score,
            "risk_level": r.risk_level,
            "risk_level_code": r.risk_level_code,
            "assessor_type": r.assessor_type,
            "operator_id": r.operator_id,
            "valid_until": r.valid_until.isoformat(),
        }
        for r in rows
    ]
