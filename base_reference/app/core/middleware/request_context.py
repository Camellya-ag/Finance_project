# 导入用途说明
# contextvars：在单次 HTTP 请求内传递 request_id，供日志 Filter 与各层读取。
# logging：为 LogRecord 注入 request_id 字段。
# re：校验客户端传入的 X-Request-ID。
# uuid：服务端生成唯一 id。

"""HTTP 请求的 request_id 上下文。

每个业务请求在中间件里绑定一个 id（可接受请求头 X-Request-ID，否则自动生成）。
logging 的 RequestIdFilter 把 id 写入行格式；DeepSeek 等线程池/子线程内需显式 copy 或 run_with_request_id。
"""

from __future__ import annotations

import contextvars
import logging
import re
import uuid
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

_MAX_INCOMING_LEN = 64
_INCOMING_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id",
    default="-",
)


def new_request_id() -> str:
    """生成新的 request_id（32 位十六进制，无连字符）。"""
    return uuid.uuid4().hex


def is_valid_request_id(value: str) -> bool:
    """与 resolve_request_id 接受规则一致，用于查询参数与路径校验。"""
    return bool(value) and len(value) <= _MAX_INCOMING_LEN and bool(_INCOMING_PATTERN.fullmatch(value))


def resolve_request_id(header_value: str | None) -> str:
    """从请求头解析 id；非法或缺失时生成新 id。"""
    if not header_value:
        return new_request_id()
    candidate = header_value.strip()
    if len(candidate) > _MAX_INCOMING_LEN:
        return new_request_id()
    if not _INCOMING_PATTERN.fullmatch(candidate):
        return new_request_id()
    return candidate


def get_request_id() -> str:
    """当前上下文中的 request_id；无 HTTP 上下文时为 '-'。"""
    return request_id_var.get()


def run_with_request_id(request_id: str, fn: Callable[[], T]) -> T:
    """在子线程或同步回调里恢复 request_id（asyncio.to_thread 等不会自动带上 ContextVar）。"""
    token = request_id_var.set(request_id)
    try:
        return fn()
    finally:
        request_id_var.reset(token)


class RequestIdFilter(logging.Filter):
    """为每条 LogRecord 设置 request_id，供 Formatter 使用。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
        return True
