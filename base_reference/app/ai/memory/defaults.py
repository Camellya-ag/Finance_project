"""默认记忆设置与规范化。"""

from typing import Any, Literal

ContextMode = Literal["full", "sliding_window", "token_budget", "summary_recent"]
LongTermScope = Literal["user", "session"]
MemoryPreset = Literal["default", "custom"]

DEFAULT_MEMORY_SETTINGS: dict[str, Any] = {
    "preset": "default",
    "context_mode": "full",
    "window_turns": 10,
    "max_context_tokens": 8000,
    "summary_max_chars": 2000,
    "long_term_enabled": False,
    "long_term_scope": "user",
}

WINDOW_TURNS_MIN = 1
WINDOW_TURNS_MAX = 25
MAX_CONTEXT_TOKENS_MIN = 2000
MAX_CONTEXT_TOKENS_MAX = 120_000
SUMMARY_MAX_CHARS_MIN = 500
SUMMARY_MAX_CHARS_MAX = 8000


def is_default_settings(data: dict[str, Any]) -> bool:
    for key, value in DEFAULT_MEMORY_SETTINGS.items():
        if key == "preset":
            continue
        if data.get(key) != value:
            return False
    return True


def normalize_memory_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """校验并返回规范化后的设置（不含 settings_version）。"""
    context_mode = raw.get("context_mode", DEFAULT_MEMORY_SETTINGS["context_mode"])
    if context_mode not in ("full", "sliding_window", "token_budget", "summary_recent"):
        raise ValueError("无效的 context_mode")

    window_turns = int(raw.get("window_turns", DEFAULT_MEMORY_SETTINGS["window_turns"]))
    if not WINDOW_TURNS_MIN <= window_turns <= WINDOW_TURNS_MAX:
        raise ValueError("window_turns 超出范围")

    max_context_tokens = int(raw.get("max_context_tokens", DEFAULT_MEMORY_SETTINGS["max_context_tokens"]))
    if not MAX_CONTEXT_TOKENS_MIN <= max_context_tokens <= MAX_CONTEXT_TOKENS_MAX:
        raise ValueError("max_context_tokens 超出范围")

    summary_max_chars = int(raw.get("summary_max_chars", DEFAULT_MEMORY_SETTINGS["summary_max_chars"]))
    if not SUMMARY_MAX_CHARS_MIN <= summary_max_chars <= SUMMARY_MAX_CHARS_MAX:
        raise ValueError("summary_max_chars 超出范围")

    long_term_enabled = bool(raw.get("long_term_enabled", DEFAULT_MEMORY_SETTINGS["long_term_enabled"]))
    long_term_scope = raw.get("long_term_scope", DEFAULT_MEMORY_SETTINGS["long_term_scope"])
    if long_term_scope not in ("user", "session"):
        raise ValueError("无效的 long_term_scope")

    normalized = {
        "context_mode": context_mode,
        "window_turns": window_turns,
        "max_context_tokens": max_context_tokens,
        "summary_max_chars": summary_max_chars,
        "long_term_enabled": long_term_enabled,
        "long_term_scope": long_term_scope,
    }
    normalized["preset"] = "default" if is_default_settings(normalized) else "custom"
    return normalized


def memory_context_mode_options() -> list[dict[str, Any]]:
    return [
        {"id": "full", "label": "全量", "description": "发送会话中的全部消息（最多 50 条）"},
        {
            "id": "sliding_window",
            "label": "滑动窗口",
            "description": "仅保留最近 N 轮对话",
            "window_turns": {"min": WINDOW_TURNS_MIN, "max": WINDOW_TURNS_MAX, "default": 10},
        },
        {
            "id": "token_budget",
            "label": "Token 预算",
            "description": "从最新消息向前累加至预算上限",
            "max_context_tokens": {
                "min": MAX_CONTEXT_TOKENS_MIN,
                "max": MAX_CONTEXT_TOKENS_MAX,
                "default": 8000,
            },
        },
        {
            "id": "summary_recent",
            "label": "摘要 + 近期",
            "description": "窗口外历史合并为摘要，并保留最近 N 轮原文",
            "window_turns": {"min": WINDOW_TURNS_MIN, "max": WINDOW_TURNS_MAX, "default": 10},
            "summary_max_chars": {
                "min": SUMMARY_MAX_CHARS_MIN,
                "max": SUMMARY_MAX_CHARS_MAX,
                "default": 2000,
            },
        },
    ]

