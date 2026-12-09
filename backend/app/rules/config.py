"""风控规则配置的读取与校验（config_data/risk_rules.yaml、risk_rule_mapping.yaml）。

阈值、名单、规则等级都在 yaml 里，代码只读不写死。读一次后缓存，改配置需重启（与 operation.yaml 一致）。
文件缺失、缺规则、取值不认识时直接抛 ValueError：风控阈值不能用猜的默认值。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml

from app.core.config import BACKEND_ROOT

CONFIG_DIR = BACKEND_ROOT / "app" / "config_data"
RULES_PATH = CONFIG_DIR / "risk_rules.yaml"
MAPPING_PATH = CONFIG_DIR / "risk_rule_mapping.yaml"

AlertLevel = Literal["blue", "yellow", "red"]
ALERT_LEVELS: tuple[AlertLevel, ...] = ("blue", "yellow", "red")  # 从低到高
RISK_LEVEL_NAMES = ("高风险", "中高风险", "中风险", "低风险")
ALERT_TYPES = frozenset({"大额交易", "频繁交易", "关联交易", "异常登录", "疑似洗钱"})  # ck_alert_type
WORK_ORDER_PRIORITIES = frozenset({"普通", "紧急", "特急"})  # ck_wo_priority
RULE_IDS: tuple[str, ...] = tuple(f"RW-{i:03d}" for i in range(1, 21))


def to_decimal(raw: Any, name: str) -> Decimal:
    if isinstance(raw, float):
        raise ValueError(f"risk_rules.yaml 的 {name} 请写成字符串，不要用浮点数")
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"risk_rules.yaml 的 {name} 不是数值：{raw!r}") from exc
    if not value.is_finite() or value < 0:
        raise ValueError(f"risk_rules.yaml 的 {name} 不合法：{raw!r}")
    return value


def norm_region(value: str | None) -> str:
    """地区比对口径：去掉首尾空白、英文转小写。"""
    return (value or "").strip().casefold()


@dataclass(frozen=True)
class RuleSpec:
    rule_id: str
    name: str
    risk_level: str  # 高风险 / 中高风险 / 中风险 / 低风险
    priority: int  # 规则原文第四条，1 最高
    alert_type: str
    params: dict[str, Any]

    def dec(self, key: str) -> Decimal:
        return to_decimal(self.params[key], f"{self.rule_id}.{key}")

    def integer(self, key: str) -> int:
        value = self.params[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"risk_rules.yaml 的 {self.rule_id}.{key} 应为非负整数")
        return value


@dataclass(frozen=True)
class GradingConfig:
    history_days: int
    confidence: dict[AlertLevel, Decimal]
    rule_level_to_alert: dict[str, AlertLevel]
    work_order_priority: dict[AlertLevel, str]
    weights: dict[str, Decimal]  # 加权综合分权重：severity / count / history，和为 1


@dataclass(frozen=True)
class RulesConfig:
    rule_version: str
    history_days: int  # 引擎组装上下文时取的历史天数
    cash_standard: Decimal
    transfer_standard: Decimal
    lists: dict[str, frozenset[str]]  # 地区名单已按 norm_region 规范化
    report_lines: tuple[Decimal, ...]
    grading: GradingConfig
    compensation_lookback_days: int
    compensation_batch_size: int
    rules: dict[str, RuleSpec]

    def spec(self, rule_id: str) -> RuleSpec:
        return self.rules[rule_id]

    def in_list(self, list_name: str, region: str | None) -> bool:
        key = norm_region(region)
        return bool(key) and key in self.lists[list_name]

    def report_standard(self, fund_channel: str | None) -> Decimal:
        return self.cash_standard if fund_channel == "现金" else self.transfer_standard


def _levels(raw: dict[str, Any], name: str) -> dict[AlertLevel, Any]:
    if set(raw) != set(ALERT_LEVELS):
        raise ValueError(f"risk_rules.yaml 的 {name} 必须正好包含 blue、yellow、red")
    return dict(raw)


def parse_rules_config(cfg: dict[str, Any]) -> RulesConfig:
    version = str(cfg["rule_version"])
    if not 1 <= len(version) <= 32:
        raise ValueError("rule_version 长度须在 1–32 之间（fin_risk_alert.rule_version）")

    g = cfg["grading"]
    raw_conf = _levels(g["confidence"], "confidence")
    confidence = {k: to_decimal(v, f"grading.confidence.{k}") for k, v in raw_conf.items()}
    level_map: dict[str, AlertLevel] = {}
    for name, level in g["rule_level_to_alert"].items():
        if name not in RISK_LEVEL_NAMES or level not in ALERT_LEVELS:
            raise ValueError(f"grading.rule_level_to_alert 取值不认识：{name} → {level}")
        level_map[name] = level
    if set(level_map) != set(RISK_LEVEL_NAMES):
        raise ValueError("grading.rule_level_to_alert 须覆盖 4 个风险等级")
    priority = _levels(g["work_order_priority"], "work_order_priority")
    if not set(priority.values()) <= WORK_ORDER_PRIORITIES:
        raise ValueError("grading.work_order_priority 只能取 普通/紧急/特急")
    raw_weights = g.get("weights", {"severity": "0.45", "count": "0.45", "history": "0.10"})
    if set(raw_weights) != {"severity", "count", "history"}:
        raise ValueError("grading.weights 必须正好包含 severity、count、history")
    weights = {k: to_decimal(v, f"grading.weights.{k}") for k, v in raw_weights.items()}
    if any(value > 1 for value in weights.values()):
        raise ValueError("grading.weights 的每个权重须在 0–1 之间")
    if abs(sum(weights.values()) - Decimal("1")) > Decimal("0.0001"):
        raise ValueError("grading.weights 的权重之和须为 1")
    grading = GradingConfig(
        history_days=int(g["history_days"]),
        confidence=confidence,
        rule_level_to_alert=level_map,
        work_order_priority=priority,
        weights=weights,
    )

    raw_lists = cfg["lists"]
    lists = {
        name: frozenset(norm_region(str(v)) for v in raw_lists[name])
        for name in ("fatf_black", "fatf_grey", "ofac", "offshore", "domestic_regions")
    }
    report_lines = tuple(to_decimal(v, "lists.report_lines") for v in raw_lists["report_lines"])

    rules: dict[str, RuleSpec] = {}
    for rule_id, r in cfg["rules"].items():
        if rule_id not in RULE_IDS:
            raise ValueError(f"risk_rules.yaml 有不认识的规则编号：{rule_id}")
        if r["risk_level"] not in RISK_LEVEL_NAMES:
            raise ValueError(f"{rule_id}.risk_level 不认识：{r['risk_level']}")
        if r["alert_type"] not in ALERT_TYPES:
            raise ValueError(f"{rule_id}.alert_type 不认识：{r['alert_type']}")
        prio = r["priority"]
        if isinstance(prio, bool) or not isinstance(prio, int) or not 1 <= prio <= 5:
            raise ValueError(f"{rule_id}.priority 须为 1–5")
        rules[rule_id] = RuleSpec(
            rule_id=rule_id,
            name=str(r["name"]),
            risk_level=r["risk_level"],
            priority=prio,
            alert_type=r["alert_type"],
            params=dict(r.get("params") or {}),
        )
    missing = set(RULE_IDS) - set(rules)
    if missing:
        raise ValueError(f"risk_rules.yaml 缺少规则：{sorted(missing)}")

    std = cfg["report_standards"]
    comp = cfg["compensation"]
    return RulesConfig(
        rule_version=version,
        history_days=int(cfg["context"]["history_days"]),
        cash_standard=to_decimal(std["cash"], "report_standards.cash"),
        transfer_standard=to_decimal(std["transfer"], "report_standards.transfer"),
        lists=lists,
        report_lines=report_lines,
        grading=grading,
        compensation_lookback_days=int(comp["lookback_days"]),
        compensation_batch_size=int(comp["batch_size"]),
        rules=rules,
    )


def _load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def get_rules_config() -> RulesConfig:
    return parse_rules_config(_load_yaml(RULES_PATH))


@lru_cache(maxsize=1)
def get_rule_mapping() -> dict[str, Any]:
    """R、RW、ST 三方映射（追溯资料，不参与匹配）。"""
    return _load_yaml(MAPPING_PATH)
