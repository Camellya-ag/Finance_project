"""请求上下文：trace_id 放在 ContextVar 里，日志、响应、审计都从这里取。"""

from __future__ import annotations

import logging
import uuid
from contextvars import ContextVar

_trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)


def new_trace_id() -> str:
    """只由服务端生成（API 1.2）。不接受客户端的 X-Request-ID。"""
    return uuid.uuid4().hex


def get_trace_id() -> str | None:
    return _trace_id.get()


def set_trace_id(value: str):
    return _trace_id.set(value)


def reset_trace_id(token) -> None:
    _trace_id.reset(token)


class TraceIdFilter(logging.Filter):
    """给每条日志补上 trace_id 字段；请求之外为 "-"。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = _trace_id.get() or "-"
        return True
