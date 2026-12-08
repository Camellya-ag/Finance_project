"""对话调用链记录：仅接收调用点明确允许的结构化字段。"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from app.core.database import get_redis
from app.core.mask import mask_text

logger = logging.getLogger("app.ai.tracing")
TRACE_TTL = 7 * 24 * 60 * 60
current_trace: ContextVar[TraceRecorder | None] = ContextVar("current_trace", default=None)
current_span: ContextVar[str | None] = ContextVar("current_span", default=None)
_ID_FIELDS = frozenset({"trace_id", "session_id", "user_id", "source_id", "product_ids"})
_MARKER = "__trace_encoded_identifier__"
_HEX_ALPHABET = "abcdefghijklmnop"


def _encode_identifier(value: str | int | float) -> dict[str, str]:
    raw = json.dumps(value, ensure_ascii=False).encode("utf-8").hex()
    return {_MARKER: "".join(_HEX_ALPHABET[int(char, 16)] for char in raw)}


def protect_identifiers(value: Any, field: str = "") -> Any:
    """保护编号；其他可能包含敏感信息的数值转为脱敏字符串。"""
    if isinstance(value, dict):
        return {key: protect_identifiers(item, key) for key, item in value.items()}
    if isinstance(value, list):
        return [protect_identifiers(item, field) for item in value]
    if field in _ID_FIELDS and isinstance(value, (str, int, float)) and mask_text(str(value)) != str(value):
        return _encode_identifier(value)
    if type(value) in (int, float):
        masked = mask_text(str(value))
        if masked != str(value):
            return masked
    return value


def restore_identifiers(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {_MARKER}:
            raw = "".join(format(_HEX_ALPHABET.index(char), "x") for char in value[_MARKER])
            return json.loads(bytes.fromhex(raw).decode("utf-8"))
        return {key: restore_identifiers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [restore_identifiers(item) for item in value]
    return value


class TraceRecorder:
    def __init__(self, trace_id: str) -> None:
        self.trace_id = trace_id
        self.started_at = datetime.now()
        self.started = time.perf_counter()
        self.spans: list[dict[str, Any]] = []

    @contextmanager
    def span(self, name: str, kind: str, attrs: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        start = time.perf_counter()
        span: dict[str, Any] = {
            "id": f"s{len(self.spans) + 1}", "parent_id": current_span.get(), "name": name,
            "kind": kind, "start_ms": int((start - self.started) * 1000), "duration_ms": 0,
            "status": "success", "attrs": attrs or {},
        }
        self.spans.append(span)
        token = current_span.set(span["id"])
        try:
            yield span["attrs"]
        except BaseException as exc:
            span["status"] = "error"
            span["attrs"]["error_type"] = type(exc).__name__
            raise
        finally:
            if span["attrs"].get("status") in ("error", "timeout") or span["attrs"].get("result") in (
                "error", "timeout"
            ):
                span["status"] = "error"
            span["duration_ms"] = int((time.perf_counter() - start) * 1000)
            current_span.reset(token)

    async def save(self, *, user_id: int, session_id: str, turn_no: int, agent_type: str,
                   intent: dict[str, Any] | None, degraded: list[str], status: str) -> None:
        data = {
            "trace_id": self.trace_id, "user_id": user_id, "session_id": session_id, "turn_no": turn_no,
            "agent_type": agent_type, "started_at": self.started_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            "total_ms": max(1, int((time.perf_counter() - self.started) * 1000)),
            "status": "degraded" if degraded and status == "success" else status,
            "intent": intent, "degraded": degraded, "spans": self.spans,
        }
        try:
            payload = mask_text(json.dumps(protect_identifiers(data), ensure_ascii=False))
            json.loads(payload)
            await get_redis().set(f"trace:{self.trace_id}", payload, ex=TRACE_TTL)
        except Exception as exc:  # noqa: BLE001 - 链路故障不影响对话
            logger.warning("链路写入失败: %s", type(exc).__name__)


async def append_span_to_trace(
    trace_id: str,
    name: str,
    kind: str,
    attrs: dict[str, Any],
    *,
    status: str = "success",
) -> bool:
    """链路保存后向已存在的 trace 追加一个事后节点（OQ-55：异步记忆抽取结果回填）。

    抽取任务在对话链路保存之后才跑完，等它完成再存链路会让用户等几秒，所以走补写：
    读出现有 trace JSON、追加 span、整体写回。并发安全口径：同一 trace 只会被本轮对话
    写一次、被本轮抽取补一次，不会跨轮竞争；读改写失败只记日志，不影响任何主流程。
    """
    try:
        redis = get_redis()
        key = f"trace:{trace_id}"
        raw = await redis.get(key)
        if raw is None:
            return False
        data = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))
        spans = data.get("spans")
        if not isinstance(spans, list):
            return False
        spans.append(
            {
                "id": f"s{len(spans) + 1}",
                "parent_id": None,
                "name": name,
                "kind": kind,
                "start_ms": data.get("total_ms", 0),
                "duration_ms": 0,
                "status": status,
                "attrs": dict(attrs),
            }
        )
        payload = mask_text(json.dumps(protect_identifiers(data), ensure_ascii=False))
        await redis.set(key, payload, ex=TRACE_TTL)
        return True
    except Exception as exc:  # noqa: BLE001 - 补写失败不允许影响对话
        logger.warning("链路补写失败: %s", type(exc).__name__)
        return False


@contextmanager
def trace_span(name: str, kind: str, attrs: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
    recorder = current_trace.get()
    if recorder is None:
        yield attrs or {}
    else:
        with recorder.span(name, kind, attrs) as span_attrs:
            yield span_attrs
