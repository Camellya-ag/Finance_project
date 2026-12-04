"""Conservative full-request budgets shared by assembly and tool loops.

UTF-8 byte counts deliberately overestimate token use; these are estimates,
never tokenizer measurements. Configure verified model limits through
MEMORY_MODEL_LIMITS_JSON: {model: {context_tokens, output_tokens, safety_tokens}}.
Unknown models use conservative server defaults. Values are read at call time.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from app.core.exceptions.errors import BusinessError


def estimate_tokens(text: str) -> int:
    return len(text.encode("utf-8"))


def _positive(value: Any, default: int, *, allow_zero: bool = False) -> int:
    try:
        number = int(value)
        return number if number >= (0 if allow_zero else 1) else default
    except (TypeError, ValueError, OverflowError):
        return default


@dataclass(frozen=True)
class ModelBudget:
    context_tokens: int
    output_tokens: int
    safety_tokens: int


def model_budget(model: str = "deepseek-chat") -> ModelBudget:
    defaults = ModelBudget(
        _positive(os.getenv("MEMORY_DEFAULT_CONTEXT_TOKENS"), 32768),
        _positive(os.getenv("MEMORY_DEFAULT_OUTPUT_TOKENS"), 4096),
        _positive(os.getenv("MEMORY_TOKEN_SAFETY_MARGIN"), 512, allow_zero=True),
    )
    try:
        limits = json.loads(os.getenv("MEMORY_MODEL_LIMITS_JSON", "{}"))
        configured = limits.get(model, {}) if isinstance(limits, dict) else {}
    except (TypeError, ValueError):
        configured = {}
    if not isinstance(configured, dict):
        configured = {}
    return ModelBudget(
        _positive(configured.get("context_tokens"), defaults.context_tokens),
        _positive(configured.get("output_tokens"), defaults.output_tokens),
        _positive(configured.get("safety_tokens"), defaults.safety_tokens, allow_zero=True),
    )


def estimate_prompt_tokens(messages: list[dict], tools: list | None = None) -> int:
    # Include tool_calls, IDs, names and protocol JSON, as well as content.
    payload: dict[str, Any] = {"messages": messages}
    if tools:
        payload["tools"] = tools
    return estimate_tokens(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))) + 16


def estimated_total_tokens(
    messages: list[dict], *, model: str = "deepseek-chat",
    output_tokens: int | None = None, tools: list | None = None, tool_tokens: int = 0,
) -> int:
    limits = model_budget(model)
    reserve = limits.output_tokens if output_tokens is None else output_tokens
    if isinstance(reserve, bool) or not isinstance(reserve, int) or reserve < 1:
        raise BusinessError("输出 token 预留必须为正整数", status_code=422)
    if isinstance(tool_tokens, bool) or not isinstance(tool_tokens, int) or tool_tokens < 0:
        raise BusinessError("工具定义 token 估算无效", status_code=422)
    return estimate_prompt_tokens(messages, tools) + reserve + limits.safety_tokens + tool_tokens


def validate_upstream_budget(
    messages: list[dict], model: str = "deepseek-chat",
    output_tokens: int | None = None, tools: list | None = None,
) -> int:
    """Return total estimate with reserve, or reject without truncating tools."""
    total = estimated_total_tokens(messages, model=model, output_tokens=output_tokens, tools=tools)
    if total > model_budget(model).context_tokens:
        raise BusinessError("上下文、工具内容与输出预留超过模型总预算，请切换记忆策略、缩短输入或降低输出上限", status_code=422)
    return total
