"""置信度计算与记忆校验（FR-703、FR-704、FR-705，架构 4.7，记忆设计 §4.2）。

置信度 3 个纯函数（记忆设计 §4.2 公式 (base + gain - penalty) × decay 的三项因子）：
- source_initial：来源初始值。需求 4 档：风评问卷 0.9、AI 对话提取 0.6、用户自述 0.4、默认值 0.2，
  不含"行为推断"（OQ-12）；未知来源按默认值 0.2（与需求 F4.3 的 .get(source, 0.2) 一致）。
- gain_penalty：证据增益与冲突惩罚，返回 (gain, penalty)。增益每条证据 +0.05、上限 +0.3；
  惩罚每次冲突 -0.1（计数为负时按 0 计，不产生负增益或负惩罚）。
- time_decay：时间衰减，每年线性衰减 20%（OQ-12），下限 0。计龄按天，参数名 age_days（OQ-23）。

base_confidence 是三者的组合：(base + gain - penalty) × decay，钳制到 [0, 1]。
记忆设计 §4.2 的 5 行示例按这套公式逐行复现（示例结果四舍五入到两位小数；
第 3 行示例写的 0.79 与公式算出的 0.7956≈0.80 有出入，以公式为准，差异已写进交接报告）。

场景重排（FR-704，需求 §6.4 FinalConfidenceRank）：
- 4 个场景的权重放 config_data/weights.yaml 的 memory_rerank 一节，读取后缓存
  （与 ranking.py 同一口径：改配置需重启；测试用 reset_scene_weights_cache）。
- 5 个因子：semantic 语义相似度、timeliness 时效、accuracy 历史准确率、base 基础置信分、
  conflict 冲突惩罚（减法项）。记忆单元没有对应字段时按需求伪代码的缺省值 0.5 计。
- 时效项用半年半衰期的指数衰减 timeliness = 2^(-age_days/180)（OQ-12）。
  注意：记忆设计伪代码写的 exp(-age_days/180) 不是半衰期衰减（180 天时剩 0.37 而不是 0.5），
  与 OQ-12"半年半衰期"冲突，以 OQ-12 为准，差异已写进交接报告。

六维校验（FR-705）：枚举、范围、时间、来源、标签、格式六类，写入 memory_units 前调用
（在 profile_tags.merge_tags 里接入），不合法时拒绝并给出原因，只挡新写入的非法单元。
"""

from __future__ import annotations

import logging
import math
import re
from datetime import UTC, datetime
from typing import Any

import yaml

from app.service.ranking import weights_path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 基础置信分（FR-703）：3 个纯函数 + 组合
# ---------------------------------------------------------------------------
SOURCE_INITIAL: dict[str, float] = {
    "风评问卷": 0.9,
    "AI对话提取": 0.6,
    "用户自述": 0.4,
    "默认值": 0.2,
}
GAIN_PER_EVIDENCE = 0.05  # 每条证据增益
MAX_GAIN = 0.30  # 证据增益上限
PENALTY_PER_CONFLICT = 0.10  # 每次冲突惩罚
ANNUAL_DECAY_RATE = 0.20  # 每年线性衰减 20%（OQ-12）
DAYS_PER_YEAR = 365
TIMELINESS_HALF_LIFE_DAYS = 180  # 时效项半年半衰期（OQ-12）


def source_initial(source: str) -> float:
    """来源初始置信度：需求 4 档，未知来源按默认值 0.2（OQ-12，不含"行为推断"）。"""
    return SOURCE_INITIAL.get(source, SOURCE_INITIAL["默认值"])


def gain_penalty(evidence_count: int, conflict_count: int) -> tuple[float, float]:
    """证据增益与冲突惩罚。增益每条 +0.05、上限 +0.3；惩罚每次 -0.1。负数计数按 0 计。"""
    gain = min(max(evidence_count, 0) * GAIN_PER_EVIDENCE, MAX_GAIN)
    penalty = max(conflict_count, 0) * PENALTY_PER_CONFLICT
    return gain, penalty


def time_decay(age_days: int) -> float:
    """线性时间衰减：每年 -20%，下限 0（新记忆 age_days=0 时为 1.0）。计龄按天（OQ-23）。"""
    return max(0.0, 1.0 - (max(age_days, 0) / DAYS_PER_YEAR) * ANNUAL_DECAY_RATE)


def base_confidence_detail(
    source: str, age_days: int = 0, evidence_count: int = 0, conflict_count: int = 0
) -> dict[str, Any]:
    """基础置信分 + 计算过程明细（需求 §6.4.1 BaseConfidenceCalc 的 calc_detail 出参，OQ-52 补齐）。

    返回 {"base_confidence": float, "calc_detail": {...}}；calc_detail 含来源初值、证据增益、
    冲突惩罚、时间衰减、计龄天数与钳制前原始分，便于审计"这个分数是怎么算出来的"。
    """
    initial = source_initial(source)
    gain, penalty = gain_penalty(evidence_count, conflict_count)
    decay = time_decay(age_days)
    raw = (initial + gain - penalty) * decay
    score = max(0.0, min(1.0, raw))
    return {
        "base_confidence": score,
        "calc_detail": {
            "source": source,
            "source_initial": initial,
            "evidence_count": max(evidence_count, 0),
            "gain": gain,
            "conflict_count": max(conflict_count, 0),
            "penalty": penalty,
            "age_days": max(age_days, 0),
            "decay": decay,
            "raw_score": round(raw, 6),
            "clamped": score != raw,
        },
    }


def base_confidence(source: str, age_days: int = 0, evidence_count: int = 0, conflict_count: int = 0) -> float:
    """基础置信分 = (来源初值 + 证据增益 − 冲突惩罚) × 时间衰减，钳制到 [0, 1]（FR-703）。"""
    return base_confidence_detail(source, age_days, evidence_count, conflict_count)["base_confidence"]


# ---------------------------------------------------------------------------
# 场景重排（FR-704）
# ---------------------------------------------------------------------------
DEFAULT_SCENE = "知识检索"
_SCENE_FACTORS = ("semantic", "timeliness", "accuracy", "base", "conflict")


def timeliness(age_days: int) -> float:
    """时效分：半年半衰期指数衰减，180 天剩一半（OQ-12）。计龄按天（OQ-23）。"""
    return math.pow(2.0, -max(age_days, 0) / TIMELINESS_HALF_LIFE_DAYS)


class SceneWeightsError(Exception):
    """场景权重配置缺失或不合法。与 ranking.WeightsConfigError 同一口径：不用默认值顶替。"""


def parse_scene_weights(raw: Any) -> dict[str, dict[str, float]]:
    """校验 weights.yaml 的 memory_rerank 一节：每个场景 5 个因子齐全、非负数。"""
    if not isinstance(raw, dict) or not raw:
        raise SceneWeightsError("权重配置缺少 memory_rerank 一节")
    out: dict[str, dict[str, float]] = {}
    for scene, weights in raw.items():
        if not isinstance(weights, dict) or set(weights) != set(_SCENE_FACTORS):
            raise SceneWeightsError(f"memory_rerank.{scene} 必须且只能包含 5 个因子：{'、'.join(_SCENE_FACTORS)}")
        parsed: dict[str, float] = {}
        for factor, value in weights.items():
            if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
                raise SceneWeightsError(f"memory_rerank.{scene}.{factor} 必须是非负数")
            parsed[factor] = float(value)
        if sum(parsed[f] for f in _SCENE_FACTORS[:4]) <= 0:
            raise SceneWeightsError(f"memory_rerank.{scene} 的加分项权重不能全为 0")
        out[str(scene)] = parsed
    if DEFAULT_SCENE not in out:
        raise SceneWeightsError(f"memory_rerank 必须包含默认场景 {DEFAULT_SCENE}")
    return out


def load_scene_weights() -> dict[str, dict[str, float]]:
    try:
        raw = yaml.safe_load(weights_path().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SceneWeightsError(f"权重配置读取失败：{type(exc).__name__}") from exc
    if not isinstance(raw, dict):
        raise SceneWeightsError("权重配置不是对象")
    return parse_scene_weights(raw.get("memory_rerank"))


_scene_cache: dict[str, dict[str, float]] | None = None


def get_scene_weights() -> dict[str, dict[str, float]]:
    global _scene_cache
    if _scene_cache is None:
        _scene_cache = load_scene_weights()
    return _scene_cache


def reset_scene_weights_cache() -> None:
    global _scene_cache
    _scene_cache = None


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def unit_age_days(unit: dict[str, Any], *, now: datetime | None = None) -> int:
    """记忆单元的计龄天数（OQ-23）：优先显式 age_days 字段，否则按 create_time 算到今天。"""
    explicit = unit.get("age_days")
    if isinstance(explicit, int | float) and not isinstance(explicit, bool) and explicit >= 0:
        return int(explicit)
    created = _parse_dt(unit.get("create_time"))
    if created is None:
        return 0
    at = now or datetime.now(UTC)
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return max(0, (at.date() - created.date()).days)


def rerank(
    memories: list[dict[str, Any]],
    scene: str,
    *,
    weights: dict[str, dict[str, float]] | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """综合置信分重排（FR-704）。返回带 final_score 的副本列表，按分数从高到低，不改传入对象。

    未知场景按默认场景"知识检索"的权重（与需求伪代码一致）。5 个因子缺省时按需求伪代码的 0.5 计：
    - semantic_similarity：语义相似度，召回时才有；直接重排的调用方可在单元上带这个键。
    - historical_accuracy：历史准确率，memory_units 结构（表设计 3.2.1）没有这一列，恒取缺省 0.5。
    - confidence：基础置信分，取单元的 confidence（兼容需求字段名 confidence_score）。
    """
    all_weights = weights if weights is not None else get_scene_weights()
    w = all_weights.get(scene, all_weights[DEFAULT_SCENE])
    at = now or datetime.now(UTC)

    ranked: list[tuple[int, dict[str, Any]]] = []
    for index, unit in enumerate(memories):
        conflict_count = unit.get("conflict_count", 0)
        if not isinstance(conflict_count, int | float) or isinstance(conflict_count, bool) or conflict_count < 0:
            conflict_count = 0
        confidence = unit.get("confidence", unit.get("confidence_score", 0.5))
        if not isinstance(confidence, int | float) or isinstance(confidence, bool):
            confidence = 0.5
        factors = {
            "semantic": float(unit.get("semantic_similarity", 0.5) or 0.0),
            "timeliness": timeliness(unit_age_days(unit, now=at)),
            "accuracy": float(unit.get("historical_accuracy", 0.5) or 0.0),
            "base": max(0.0, min(1.0, float(confidence))),
        }
        score = (
            w["semantic"] * factors["semantic"]
            + w["timeliness"] * factors["timeliness"]
            + w["accuracy"] * factors["accuracy"]
            + w["base"] * factors["base"]
            - w["conflict"] * conflict_count * PENALTY_PER_CONFLICT
        )
        ranked.append((index, {**unit, "final_score": max(0.0, min(1.0, score))}))

    # 同分保持原顺序（稳定排序），不按内容猜测相关性
    ranked.sort(key=lambda pair: (-pair[1]["final_score"], pair[0]))
    return [unit for _index, unit in ranked]


# ---------------------------------------------------------------------------
# 六维校验（FR-705）
# ---------------------------------------------------------------------------
VALID_INFO_TYPES = ("客观事实", "主观观点")
VALID_STATUSES = ("active", "demoted", "archived", "deleted")  # 表设计 3.2.1
VALID_SOURCES = tuple(SOURCE_INITIAL)  # 需求 4 档（OQ-12）
TAG_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")  # 英文蛇形命名（与抽取提示词一致，1–64 字符）
MAX_CONTENT_LENGTH = 2000
MAX_EVIDENCE_LENGTH = 500  # 与 normalize_extraction 的截断一致
REQUIRED_FIELDS = ("id", "tag", "content", "info_type", "source", "confidence", "create_time", "update_time", "status")
COUNT_FIELDS = ("evidence_count", "conflict_count", "recall_count")


def validate_unit(unit: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """记忆单元六维校验（FR-705）。返回 {"valid": bool, "errors": [...]}，errors 带维度前缀。

    六类：枚举、范围、时间、来源、标签、格式。单元不是字典时整体判格式错误。
    """
    if not isinstance(unit, dict):
        return {"valid": False, "errors": ["格式：记忆单元必须是对象"]}
    errors: list[str] = []
    at = now or datetime.now(UTC)
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)

    # 1. 格式：必填字段齐全、基本类型正确、日期时间字符串可解析
    missing = [key for key in REQUIRED_FIELDS if key not in unit or unit.get(key) is None]
    if missing:
        errors.append(f"格式：缺少必填字段 {'、'.join(missing)}")
    if not isinstance(unit.get("id"), str) or not str(unit.get("id", "")).strip():
        errors.append("格式：id 必须是非空字符串")
    content = unit.get("content")
    if content is not None and not isinstance(content, str):
        errors.append("格式：content 必须是字符串")
    evidence = unit.get("evidence")
    if evidence is not None and not isinstance(evidence, str):
        errors.append("格式：evidence 必须是字符串")
    create_time = _parse_dt(unit.get("create_time")) if "create_time" in unit else None
    update_time = _parse_dt(unit.get("update_time")) if "update_time" in unit else None
    if "create_time" in unit and unit.get("create_time") is not None and create_time is None:
        errors.append("格式：create_time 不是合法的日期时间")
    if "update_time" in unit and unit.get("update_time") is not None and update_time is None:
        errors.append("格式：update_time 不是合法的日期时间")
    valid_until_raw = unit.get("valid_until")
    valid_until = _parse_dt(valid_until_raw) if valid_until_raw is not None else None
    if valid_until_raw is not None and valid_until is None:
        errors.append("格式：valid_until 不是合法的日期")

    # 2. 标签：蛇形命名、内容非空且长度有界
    tag = unit.get("tag")
    if tag is not None and (not isinstance(tag, str) or not TAG_PATTERN.match(tag)):
        errors.append("标签：tag 必须是英文蛇形命名（小写字母开头，字母数字下划线，1–64 字符）")
    if isinstance(content, str):
        if not content.strip():
            errors.append("标签：content 不能为空")
        elif len(content) > MAX_CONTENT_LENGTH:
            errors.append(f"标签：content 超长（{len(content)} > {MAX_CONTENT_LENGTH}）")
    if isinstance(evidence, str) and len(evidence) > MAX_EVIDENCE_LENGTH:
        errors.append(f"标签：evidence 超长（{len(evidence)} > {MAX_EVIDENCE_LENGTH}）")

    # 3. 枚举：info_type、status 在表设计 3.2.1 的取值内
    if unit.get("info_type") is not None and unit.get("info_type") not in VALID_INFO_TYPES:
        errors.append(f"枚举：info_type 必须是 {'/'.join(VALID_INFO_TYPES)}，收到 {unit.get('info_type')!r}")
    if unit.get("status") is not None and unit.get("status") not in VALID_STATUSES:
        errors.append(f"枚举：status 必须是 {'/'.join(VALID_STATUSES)}，收到 {unit.get('status')!r}")

    # 4. 范围：confidence 在 [0, 1]，计数非负整数
    confidence = unit.get("confidence")
    if confidence is not None:
        if isinstance(confidence, bool) or not isinstance(confidence, int | float):
            errors.append("范围：confidence 必须是数值")
        elif not 0.0 <= confidence <= 1.0:
            errors.append(f"范围：confidence 超出 [0, 1]：{confidence}")
    for key in COUNT_FIELDS:
        value = unit.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            errors.append(f"范围：{key} 必须是非负整数")

    # 5. 来源：只取需求 4 档；source_confidence 有值时必须在 [0, 1]
    source = unit.get("source")
    if source is not None and source not in VALID_SOURCES:
        errors.append(f"来源：source 必须是 {'/'.join(VALID_SOURCES)} 之一，收到 {source!r}")
    source_conf = unit.get("source_confidence")
    if source_conf is not None and (
        isinstance(source_conf, bool) or not isinstance(source_conf, int | float) or not 0.0 <= source_conf <= 1.0
    ):
        errors.append(f"来源：source_confidence 超出 [0, 1]：{source_conf!r}")

    # 6. 时间：update_time 不早于 create_time；create_time 不在未来；valid_until 不早于 create_time
    if create_time is not None and update_time is not None and update_time < create_time:
        errors.append("时间：update_time 早于 create_time")
    if create_time is not None and create_time.date() > at.date():
        errors.append("时间：create_time 在未来")
    if valid_until is not None and create_time is not None and valid_until.date() < create_time.date():
        errors.append("时间：valid_until 早于 create_time")

    return {"valid": not errors, "errors": errors}
