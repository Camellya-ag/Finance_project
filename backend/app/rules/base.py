"""规则基类、注册表与批量判定（FR-601，架构 4.5 的 BaseRiskRule 策略模式）。

    @register
    class RW001(BaseRiskRule):
        rule_id = "RW-001"
        def match(self, ctx: RuleContext) -> RuleHit | None: ...

    get_rule("RW-001")              # 按 RW 编号取一个实例（阈值来自 risk_rules.yaml）
    build_rules()                   # 20 条规则实例，按编号排序
    evaluate_rules(ctx)             # 跑全部规则 → Evaluation(hits, skipped)

规则是确定性代码，不用 LLM；只读 RuleContext、不查库。
uses_amount=True 的规则在本笔金额为空（赎回受理时）时整条跳过，记在 skipped 里；
按笔数判断的规则（uses_amount=False）照常执行（表设计 3.4）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from app.rules.config import RulesConfig, RuleSpec, get_rules_config
from app.rules.context import RuleContext


@dataclass(frozen=True)
class RuleHit:
    rule_id: str
    rule_name: str
    risk_level: str  # 规则自带等级：高风险 / 中高风险 / 中风险 / 低风险
    detail: str  # 命中依据，已脱敏（不含账号全号、姓名）
    evidence_ids: tuple[int, ...] = ()  # 作为依据的流水 ID（含本笔）

    def to_dict(self) -> dict[str, str]:
        return {
            "rule_id": self.rule_id,
            "rule_name": self.rule_name,
            "risk_level": self.risk_level,
            "detail": self.detail,
        }


class BaseRiskRule(ABC):
    rule_id: ClassVar[str]
    uses_amount: ClassVar[bool] = True

    def __init__(self, config: RulesConfig) -> None:
        self.config = config
        self.spec: RuleSpec = config.spec(self.rule_id)

    @property
    def name(self) -> str:
        return self.spec.name

    def hit(self, detail: str, evidence: Sequence[int] = ()) -> RuleHit:
        return RuleHit(
            rule_id=self.rule_id,
            rule_name=self.spec.name,
            risk_level=self.spec.risk_level,
            detail=detail,
            evidence_ids=tuple(sorted(set(evidence))),
        )

    def skips(self, ctx: RuleContext) -> bool:
        """本笔金额为空（赎回受理时）且本规则按金额判断：整条跳过。"""
        return self.uses_amount and ctx.txn.amount is None

    def evaluate(self, ctx: RuleContext) -> RuleHit | None:
        """命中返回 RuleHit，否则 None。按金额判断的规则遇到金额为空的本笔直接返回 None。"""
        if self.skips(ctx):
            return None
        return self.match(ctx)

    @abstractmethod
    def match(self, ctx: RuleContext) -> RuleHit | None:
        """规则本体。uses_amount=True 的规则可以用 ctx.amount（此时一定不为空）。"""


_REGISTRY: dict[str, type[BaseRiskRule]] = {}


def register(cls: type[BaseRiskRule]) -> type[BaseRiskRule]:
    if cls.rule_id in _REGISTRY:
        raise ValueError(f"规则重复注册：{cls.rule_id}")
    _REGISTRY[cls.rule_id] = cls
    return cls


def registered_rule_ids() -> list[str]:
    return sorted(_REGISTRY)


def get_rule(rule_id: str, config: RulesConfig | None = None) -> BaseRiskRule:
    try:
        cls = _REGISTRY[rule_id]
    except KeyError:
        raise KeyError(f"没有这条规则：{rule_id}") from None
    return cls(config or get_rules_config())


def build_rules(config: RulesConfig | None = None) -> list[BaseRiskRule]:
    cfg = config or get_rules_config()
    return [_REGISTRY[rid](cfg) for rid in sorted(_REGISTRY)]


@dataclass(frozen=True)
class Evaluation:
    hits: list[RuleHit] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # 本笔金额为空而跳过的规则


def evaluate_rules(ctx: RuleContext, rules: Sequence[BaseRiskRule] | None = None) -> Evaluation:
    hits: list[RuleHit] = []
    skipped: list[str] = []
    for rule in rules if rules is not None else build_rules():
        if rule.skips(ctx):
            skipped.append(rule.rule_id)
            continue
        result = rule.match(ctx)
        if result is not None:
            hits.append(result)
    return Evaluation(hits=hits, skipped=skipped)
