"""标签抽取（FR-202）：从对话文本抽取画像标签，以及标签冲突合并（FR-203）。

抽取：调用 LLM（chat_json），输出 JSON 列表，每项 {tag, value, info_type, evidence}：
- source 固定为 "AI对话提取"，confidence 固定 0.6（OQ-12 的来源置信度档位）。
- info_type 取 "客观事实" / "主观观点"：偏好、目标、风险态度等客户表达归主观观点；
  收入、资产、年龄、持仓、交易金额等可核验数据归客观事实。LLM 漏填或填错时按标签默认。
- value 在入库前做轻量归一（风险偏好、投资目标、定投金额、产品类型简称），
  避免同一含义因表述差异分裂成多个单元；未覆盖的取值原样保留。
- evidence 是原话摘录，写入前脱敏（mask_text）；送入 LLM 的文本由 LLM 客户端的
  占位符机制脱敏，这里再对返回的摘录做一次掩码兜底。
- LLM 失败、返回不可解析或结构不对时返回空列表并记日志（降级），不阻断画像创建/更新：
  标签是增强信息，按保守原则宁可不抽也不写错（架构 4.7 的简版 process_dialogue）。

冲突合并（FR-203，表设计 3.2.1）：纯函数 merge_tags。规则按名照写：
- "高置信覆盖低置信"：新标签来源置信度更高 → 覆盖，旧的 status 改 demoted。
- "同源新覆盖旧"：同一来源 → 新的覆盖旧的（不论置信度）。
- "低置信不覆盖高置信"：新标签来源置信度更低 → 拒绝，但同样写入冲突记录。
同一 tag 只保留一个 active；被拒的标签也进 tag_conflicts（API 2.5）。
置信度比较用来源档位（风评问卷 0.9 > AI对话提取 0.6 > 用户自述 0.4 > 默认值 0.2）。

六维校验（FR-705，架构 4.7）：新单元在合并进 memory_units 之前先过 confidence.validate_unit，
不合法的直接拒绝（进 rejected，原因带维度前缀），不写冲突记录、不影响已有单元——只挡新写入。
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.mask import mask_text
from app.service.confidence import validate_unit

logger = logging.getLogger(__name__)

# 来源置信度档位（OQ-12，需求 4 档，不含"行为推断"）
SOURCE_CONFIDENCE: dict[str, float] = {
    "风评问卷": 0.9,
    "AI对话提取": 0.6,
    "用户自述": 0.4,
    "默认值": 0.2,
}

RULE_HIGH_OVER_LOW = "高置信覆盖低置信"
RULE_SAME_SOURCE_NEW_OVER_OLD = "同源新覆盖旧"
RULE_LOW_NOT_OVER_HIGH = "低置信不覆盖高置信"

EXTRACTION_SOURCE = "AI对话提取"
EXTRACTION_CONFIDENCE = SOURCE_CONFIDENCE[EXTRACTION_SOURCE]

_TAG_VALID_UNTIL_YEARS = 1  # 标签有效期 1 年（FR-706 的过期判定基准）


# ---------------------------------------------------------------------------
# 抽取
# ---------------------------------------------------------------------------
_EXTRACT_PROMPT = """你是投资者画像标签抽取器。从下面的客户对话中抽取画像标签。

要求：
- 只输出 JSON 对象：{"tags": [{"tag": ..., "value": ..., "info_type": ..., "evidence": ...}]}
- tag 用英文蛇形命名，例如 risk_preference、investment_goal、max_loss_tolerance、income_level、investment_horizon。
- 客户对产品类型的明确偏好（想买/只想买/喜欢买/偏好/不要某类产品），tag 一律用 product_preference，value 用产品类型名
  （如 债券基金、货币基金、银行理财）；不要把产品类型偏好错当成 risk_preference——类型不等于风险等级。
  同一含义不要造第二个 tag（不要用 investment_preference、investment_product_preference 等同义名）。
- info_type 只能取 "客观事实" 或 "主观观点"：
  * 客观事实：可核验的客户属性或数据，例如年收入、可投资资产、年龄、职业、持仓、交易金额。
  * 主观观点：客户的偏好、目标、态度或计划，例如"偏好债券基金""希望稳健增值""每月定投 3000 元"。
- value 用简短中文概括，并复用规范表述：risk_preference 只能取 保守/稳健/平衡/进取/激进；
  investment_goal 优先取 稳健增值/资本增值/养老规划/子女教育；investment_amount 写成 "3000元/月" 或 "50000元"。
- 同一含义必须复用同一个 tag 和 value 表述，不要每轮换一种说法；客户重复原话时输出与上次相同的 tag/value。
- evidence 是对话里支撑这个标签的原话摘录，原样引用，不要改写。
- 没有可抽取的内容时输出 {"tags": []}，不要编造。

对话：
"""

# 标签名归一（OQ-55 补充）：LLM 自由生成 tag 容易产生同义别名，merge_tags 按精确 tag 匹配，
# 别名会让同一含义分裂成多个 active 单元并存。未覆盖的 tag 原样保留——宁缺毋滥，不乱猜。
_TAG_ALIASES: dict[str, str] = {
    "investment_preference": "product_preference",
    "investment_product_preference": "product_preference",
    "product_type_preference": "product_preference",
    "fund_preference": "product_preference",
    "risk_tolerance_level": "risk_tolerance",
    "investment_period": "investment_horizon",
    "investment_term": "investment_horizon",
}

# 主观表达类标签：LLM 漏填 info_type 时默认归"主观观点"，其余标签默认"客观事实"。
_SUBJECTIVE_TAGS = frozenset(
    {
        "risk_preference",
        "investment_goal",
        "investment_horizon",
        "product_preference",
        "max_loss_tolerance",
        "liquidity_preference",
    }
)

_PRODUCT_ALIASES: dict[str, str] = {
    "债基": "债券基金",
    "货基": "货币基金",
    "股基": "股票基金",
    "混基": "混合基金",
    "指数基": "指数基金",
}

_AMOUNT_RE = re.compile(r"(?P<num>\d+(?:\.\d+)?)\s*(?P<scale>万|千)?")
_AMOUNT_PERIODS: tuple[tuple[str, str], ...] = (
    ("每个季度", "季度"),
    ("每季度", "季度"),
    ("每个月", "月"),
    ("每月", "月"),
    ("每年", "年"),
    ("每周", "周"),
    ("每天", "日"),
    ("一次性", ""),
    ("季度", "季度"),
    ("月", "月"),
    ("年", "年"),
    ("周", "周"),
    ("日", "日"),
)


def canonical_tag(tag: str) -> str:
    """把 LLM 生成的同义 tag 名归一到规范名，未知名原样返回。"""
    return _TAG_ALIASES.get(tag, tag)


def _normalize_risk_preference(value: str) -> str:
    """风险偏好归一到五档；未识别原样返回。"""
    rules = (
        ("保守", ("保守", "低风险", "不愿承担")),
        ("稳健", ("稳健", "中低风险")),
        ("平衡", ("平衡", "中等风险")),
        ("进取", ("进取", "积极", "中高风险")),
        ("激进", ("激进", "高风险")),
    )
    for canonical, keywords in rules:
        if any(keyword in value for keyword in keywords):
            return canonical
    return value


def _normalize_investment_goal(value: str) -> str:
    rules = (
        ("养老规划", ("养老",)),
        ("子女教育", ("子女教育", "教育金", "孩子教育")),
        ("稳健增值", ("稳健增值", "保值增值", "稳健增长")),
        ("资本增值", ("资本增值", "快速增值", "高收益")),
    )
    for canonical, keywords in rules:
        if any(keyword in value for keyword in keywords):
            return canonical
    return value


def _normalize_amount(value: str) -> str:
    """把"每月3000元 / 3000元/月 / 每个月 3000"统一成 "3000元/月"；无法识别原样返回。"""
    if "%" in value:
        return value
    match = _AMOUNT_RE.search(value)
    if match is None:
        return value
    number = float(match.group("num"))
    scale = match.group("scale")
    if scale == "万":
        number *= 10_000
    elif scale == "千":
        number *= 1_000
    period = ""
    for keyword, unit in _AMOUNT_PERIODS:
        if keyword in value:
            period = unit
            break
    text = f"{number:g}"
    return f"{text}元/{period}" if period else f"{text}元"


def _normalize_value(tag: str, value: str) -> str:
    """按标签做轻量值归一；未知标签或无法识别时保留原值。"""
    text = value.strip()
    if not text:
        return text
    if tag == "risk_preference":
        return _normalize_risk_preference(text)
    if tag == "investment_goal":
        return _normalize_investment_goal(text)
    if tag == "investment_amount":
        return _normalize_amount(text)
    if tag == "product_preference":
        return _PRODUCT_ALIASES.get(text, text.replace("型基金", "基金"))
    return text


def _default_info_type(tag: str) -> str:
    return "主观观点" if tag in _SUBJECTIVE_TAGS else "客观事实"


def _normalize_info_type(raw: Any, tag: str) -> str:
    # 偏好/目标/期限/风险态度这几类标签本身就是客户表达，不接受 LLM 标成"客观事实"：
    # 否则同一句"我偏好债券基金"会因模型随机性在主客观之间跳变（验收第 20 项）。
    if tag in _SUBJECTIVE_TAGS:
        return "主观观点"
    if raw in ("客观事实", "主观观点"):
        return raw
    return _default_info_type(tag)


@dataclass(frozen=True)
class ExtractedTag:
    """FR-202 验收字段：tag、value、source、confidence、evidence；info_type 供 FR-707 主客观分类。"""

    tag: str
    value: str
    source: str
    confidence: float
    evidence: str
    info_type: str = "客观事实"


def normalize_extraction(item: dict[str, Any]) -> ExtractedTag | None:
    """把 LLM 返回的一项规整成 ExtractedTag；字段缺失或类型不对时丢弃该项。"""
    tag = item.get("tag")
    value = item.get("value", item.get("content"))
    evidence = item.get("evidence", "")
    if not isinstance(tag, str) or not tag.strip() or not isinstance(value, str) or not value.strip():
        return None
    canonical = canonical_tag(tag.strip())
    return ExtractedTag(
        tag=canonical,
        value=_normalize_value(canonical, value),
        source=EXTRACTION_SOURCE,
        confidence=EXTRACTION_CONFIDENCE,
        evidence=(mask_text(str(evidence).strip()) or "")[:500],
        info_type=_normalize_info_type(item.get("info_type"), canonical),
    )


async def extract_tags(
    dialogue_text: str,
    *,
    masker: Any = None,
    customer_names: tuple[str, ...] | list[str] = (),
) -> list[ExtractedTag]:
    """从对话文本抽取标签。LLM 失败或输出不可解析时返回空列表（降级，不阻断主流程）。

    masker / customer_names（OQ-52）：送外部 LLM 前姓名必须换占位符，与对话主链路同口径。
    调用方传入的 masker 与本轮对话共用一套编号，返回内容里的占位符由客户端自动还原。
    """
    if not dialogue_text or not dialogue_text.strip():
        return []
    from app.ai.llm.client import get_llm_client

    messages = [{"role": "user", "content": _EXTRACT_PROMPT + dialogue_text.strip()}]
    try:
        kw: dict[str, Any] = {}
        if masker is not None:
            kw["masker"] = masker
        if customer_names:
            kw["customer_names"] = customer_names
        data, _res = await get_llm_client().chat_json(messages, **kw)
    except Exception as exc:  # noqa: BLE001 - 降级路径：任何失败都不阻断画像写入
        logger.warning("标签抽取失败，按空结果降级: %s", type(exc).__name__)
        return []
    raw = data.get("tags", data.get("items", []))
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if isinstance(item, dict):
            tag = normalize_extraction(item)
            if tag is not None:
                out.append(tag)
    return out


# ---------------------------------------------------------------------------
# 冲突合并（纯函数）
# ---------------------------------------------------------------------------
def source_confidence(source: str) -> float:
    return SOURCE_CONFIDENCE.get(source, SOURCE_CONFIDENCE["默认值"])


@dataclass
class MergeResult:
    memory_units: list[dict[str, Any]]
    conflicts_added: list[dict[str, Any]] = field(default_factory=list)
    applied: list[dict[str, Any]] = field(default_factory=list)  # 覆盖或新增成功的标签
    rejected: list[dict[str, Any]] = field(default_factory=list)  # 被拒的标签（低置信不覆盖高置信）


def _now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def new_memory_unit(
    *,
    tag: str,
    content: str,
    source: str,
    evidence: str,
    info_type: str = "客观事实",
    now: str | None = None,
) -> dict[str, Any]:
    """新建一个 active 记忆单元，结构按表设计 3.2.1。"""
    now = now or _now_iso()
    valid_until = (datetime.now(UTC).astimezone() + timedelta(days=365 * _TAG_VALID_UNTIL_YEARS)).date().isoformat()
    return {
        "id": uuid.uuid4().hex[:12],
        "tag": tag,
        "content": mask_text(content) or content,
        "info_type": info_type,
        "source": source,
        "source_confidence": source_confidence(source),
        "confidence": source_confidence(source),
        "evidence": mask_text(evidence) or "",
        "evidence_count": 1 if evidence else 0,
        "conflict_count": 0,
        "recall_count": 0,
        "create_time": now,
        "update_time": now,
        "last_recall_time": None,
        "status": "active",
        "valid_until": valid_until,
    }


def _conflict_record(tag: str, kept: dict, dropped: dict, rule: str, now: str) -> dict[str, Any]:
    return {
        "tag": tag,
        "kept": {"source": kept["source"], "content": kept["content"], "confidence": kept["confidence"]},
        "dropped": {"source": dropped["source"], "content": dropped["content"], "confidence": dropped["confidence"]},
        "rule": rule,
        "at": now,
    }


def merge_tags(
    memory_units: list[dict[str, Any]] | None,
    new_tags: list[dict[str, Any]],
    *,
    now: str | None = None,
) -> MergeResult:
    """把新标签按冲突策略合并进 memory_units（不改动传入列表，返回新列表）。

    new_tags 每项至少含 {tag, content, source}，可含 evidence、info_type。
    """
    now = now or _now_iso()
    units = [dict(u) for u in (memory_units or [])]
    result = MergeResult(memory_units=units)

    for nt in new_tags:
        tag, content, source = nt["tag"], nt["content"], nt["source"]
        evidence = nt.get("evidence", "")
        active_idx = next(
            (i for i, u in enumerate(units) if u["tag"] == tag and u["status"] == "active"), None
        )
        new_unit = new_memory_unit(
            tag=tag,
            content=content,
            source=source,
            evidence=evidence,
            info_type=nt.get("info_type", "客观事实"),
            now=now,
        )

        # 六维校验（FR-705）：不合法的新单元直接拒绝，不写冲突记录、不动已有单元
        validation = validate_unit(new_unit)
        if not validation["valid"]:
            reason = "；".join(validation["errors"])
            result.rejected.append({"tag": tag, "content": content, "source": source, "reason": f"校验失败：{reason}"})
            continue

        if active_idx is None:
            units.append(new_unit)
            result.applied.append({"tag": tag, "content": content, "source": source, "action": "added"})
            continue

        old = units[active_idx]
        new_conf = source_confidence(source)
        old_conf = source_confidence(old["source"])

        # 存量纠偏：主观表达类标签的 info_type 是确定口径，修复前已写入的存量
        # 单元可能在 LLM 误判下标成"客观事实"。一旦该单元再次被合并触及（同证据
        # 确认或被覆盖前），顺手把 info_type 拨正，不回写未被触及的存量。
        if tag in _SUBJECTIVE_TAGS and old.get("info_type") != "主观观点":
            old["info_type"] = "主观观点"

        if new_conf < old_conf:
            # 低置信不覆盖高置信：拒绝，但要记录（FR-203、API 2.5）
            conflict = _conflict_record(tag, kept=old, dropped=new_unit, rule=RULE_LOW_NOT_OVER_HIGH, now=now)
            result.conflicts_added.append(conflict)
            result.rejected.append({"tag": tag, "content": content, "source": source, "reason": RULE_LOW_NOT_OVER_HIGH})
            old["conflict_count"] = int(old.get("conflict_count", 0)) + 1
            old["update_time"] = now
            continue

        rule = RULE_SAME_SOURCE_NEW_OVER_OLD if source == old["source"] else RULE_HIGH_OVER_LOW
        # 内容相同或原话完全相同的同源重复写入不算冲突，只刷新证据。
        # 原话相同但 LLM 换了表述（如"每月3000元" vs "3000元/月"）时保留旧值，
        # 避免同一句客户原话被拆成两个单元，也保证 evidence_count 精确递增。
        same_evidence = bool(evidence) and evidence == (old.get("evidence") or "")
        if source == old["source"] and (content == old["content"] or same_evidence):
            old["evidence_count"] = int(old.get("evidence_count", 0)) + (1 if evidence else 0)
            if evidence:
                old["evidence"] = mask_text(evidence) or ""
            old["update_time"] = now
            result.applied.append(
                {
                    "tag": tag,
                    "content": old["content"],
                    "source": source,
                    "action": "confirmed",
                    "matched_by": "content" if content == old["content"] else "evidence",
                }
            )
            continue

        conflict = _conflict_record(tag, kept=new_unit, dropped=old, rule=rule, now=now)
        result.conflicts_added.append(conflict)
        old["status"] = "demoted"
        old["conflict_count"] = int(old.get("conflict_count", 0)) + 1
        old["update_time"] = now
        units.append(new_unit)
        result.applied.append({"tag": tag, "content": content, "source": source, "action": "override", "rule": rule})

    return result


def active_confidence_average(memory_units: list[dict[str, Any]] | None) -> float | None:
    """confidence_score：active 标签 confidence 的算术平均，保留两位小数；没有有效标签时为 None。"""
    actives = [u for u in (memory_units or []) if u.get("status") == "active"]
    if not actives:
        return None
    return round(sum(float(u["confidence"]) for u in actives) / len(actives), 2)


def merge_conflict_log(existing: list[dict[str, Any]] | None, added: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """冲突记录只追加不覆盖（表设计 3.2.1）。"""
    return list(existing or []) + added


def serialize_units(memory_units: list[dict[str, Any]]) -> str:
    return json.dumps(memory_units, ensure_ascii=False, default=str)
