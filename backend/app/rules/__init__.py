"""风控规则（FR-601）：20 条 RW 规则的策略类、注册表和配置。

    from app.rules import RuleContext, evaluate_rules, get_rule

导入本包即完成 20 条规则的注册（rw_rules 模块里的 @register）。
"""

from app.rules import rw_rules  # noqa: F401  导入即注册
from app.rules.base import BaseRiskRule, Evaluation, RuleHit, build_rules, evaluate_rules, get_rule, registered_rule_ids
from app.rules.config import RULE_IDS, RulesConfig, RuleSpec, get_rule_mapping, get_rules_config
from app.rules.context import AccountView, CustomerView, RuleContext, TxnView

__all__ = [
    "RULE_IDS",
    "AccountView",
    "BaseRiskRule",
    "CustomerView",
    "Evaluation",
    "RuleContext",
    "RuleHit",
    "RuleSpec",
    "RulesConfig",
    "TxnView",
    "build_rules",
    "evaluate_rules",
    "get_rule",
    "get_rule_mapping",
    "get_rules_config",
    "registered_rule_ids",
]
