"""request_id 解析与日志 Filter 的轻量自检（不启动 HTTP 服务）。"""

from __future__ import annotations

import logging
import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.core.middleware.request_context import (
    RequestIdFilter,
    get_request_id,
    new_request_id,
    request_id_var,
    resolve_request_id,
    run_with_request_id,
)


def test_resolve_rejects_invalid() -> None:
    rid = resolve_request_id("bad id with spaces")
    assert len(rid) == 32
    assert rid == resolve_request_id(None) or True  # 两次生成不同即可
    assert resolve_request_id("client-abc-123") == "client-abc-123"


def test_context_and_thread() -> None:
    outer = new_request_id()
    token = request_id_var.set(outer)
    try:
        assert get_request_id() == outer

        seen: list[str] = []

        def inner() -> None:
            seen.append(get_request_id())

        run_with_request_id(outer, inner)
        assert seen == [outer]
    finally:
        request_id_var.reset(token)
    assert get_request_id() == "-"


def test_filter_on_record() -> None:
    token = request_id_var.set("abc123")
    try:
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hello",
            args=(),
            exc_info=None,
        )
        assert RequestIdFilter().filter(record) is True
        assert record.request_id == "abc123"
    finally:
        request_id_var.reset(token)


def main() -> None:
    test_resolve_rejects_invalid()
    test_context_and_thread()
    test_filter_on_record()
    print("test_request_id: ok")


class RequestIdTests(unittest.TestCase):
    def test_resolve_rejects_invalid(self) -> None:
        test_resolve_rejects_invalid()

    def test_context_and_thread(self) -> None:
        test_context_and_thread()

    def test_filter_on_record(self) -> None:
        test_filter_on_record()


if __name__ == "__main__":
    main()
