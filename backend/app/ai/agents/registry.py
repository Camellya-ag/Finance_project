"""Agent 注册表与工厂（架构 3.3）。

已上线：客服（D2）、数据分析（D4）、投顾（D5）、业务操作（D6）。
其余 agent_type 是合法取值，但返回 400"该 Agent 尚未上线"，不是 500。
能力上限在 Agent 构造时登记给 authorize；这里不在导入时登记，避免改变其他模块对"未登记 Agent 一律拒绝"的预期。
"""

from __future__ import annotations

from app.ai.agents.base import AgentBase
from app.core.exceptions import BadRequestError

AGENT_TYPES: tuple[str, ...] = ("customer", "advisor", "risk", "analyst", "operator")

_AGENT_CLASSES: dict[str, type[AgentBase]] = {}


def register_agent(cls: type[AgentBase]) -> type[AgentBase]:
    _AGENT_CLASSES[cls.name] = cls
    return cls


def _ensure_builtin() -> None:
    if "customer" not in _AGENT_CLASSES:
        from app.ai.agents import customer  # noqa: F401  导入时用 @register_agent 登记
    if "analyst" not in _AGENT_CLASSES:
        from app.ai.agents import analyst  # noqa: F401
    if "advisor" not in _AGENT_CLASSES:
        from app.ai.agents import advisor  # noqa: F401
    if "operator" not in _AGENT_CLASSES:
        from app.ai.agents import operator  # noqa: F401
    if "risk" not in _AGENT_CLASSES:
        from app.ai.agents import risk  # noqa: F401


def online_agent_types() -> list[str]:
    _ensure_builtin()
    return sorted(_AGENT_CLASSES)


def get_agent(agent_type: str) -> AgentBase:
    _ensure_builtin()
    cls = _AGENT_CLASSES.get(agent_type)
    if cls is None:
        if agent_type in AGENT_TYPES:
            raise BadRequestError("该 Agent 尚未上线")
        raise BadRequestError("不支持的 agent_type")
    return cls()


# 归档里的中文名 ↔ API 取值（表设计 3.9：agent_type 存中文）。未上线的 Agent 也先列出，历史接口可以还原。
AGENT_LABELS: dict[str, str] = {
    "customer": "客服",
    "advisor": "投顾",
    "risk": "风控",
    "analyst": "数据分析",
    "operator": "业务操作",
}
LABEL_TO_AGENT: dict[str, str] = {v: k for k, v in AGENT_LABELS.items()}
