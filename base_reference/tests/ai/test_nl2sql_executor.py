"""NL2SQL 校验单元测试。在 student_system-master 根目录：python scripts/test_nl2sql_executor.py"""

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.ai.nl2sql.executor import assert_readonly_whitelist_sql, enforce_row_limit


def test_rejects_delete():
    err = assert_readonly_whitelist_sql("DELETE FROM students")
    assert err is not None
    assert "SELECT" in err or "禁止" in err


def test_rejects_forbidden_table():
    err = assert_readonly_whitelist_sql("SELECT * FROM users")
    assert err is not None


def test_rejects_ai_table():
    err = assert_readonly_whitelist_sql("SELECT id FROM ai_memory_facts LIMIT 1")
    assert err is not None


def test_accepts_whitelist_select():
    err = assert_readonly_whitelist_sql(
        "SELECT id FROM students WHERE is_deleted = 1 LIMIT 10"
    )
    assert err is None


def test_enforce_limit_appends():
    sql = "SELECT id FROM students WHERE is_deleted = 1"
    new_sql, capped = enforce_row_limit(sql, max_rows=500)
    assert "LIMIT" in new_sql.upper()
    assert capped in (True, False)


def test_enforce_limit_caps_large():
    sql = "SELECT id FROM students LIMIT 9999"
    new_sql, capped = enforce_row_limit(sql, max_rows=500)
    assert "500" in new_sql
    assert capped is True


class Nl2SqlExecutorTests(unittest.TestCase):
    def test_rejects_delete(self) -> None:
        test_rejects_delete()

    def test_rejects_forbidden_table(self) -> None:
        test_rejects_forbidden_table()

    def test_rejects_ai_table(self) -> None:
        test_rejects_ai_table()

    def test_accepts_whitelist_select(self) -> None:
        test_accepts_whitelist_select()

    def test_enforce_limit_appends(self) -> None:
        test_enforce_limit_appends()

    def test_enforce_limit_caps_large(self) -> None:
        test_enforce_limit_caps_large()


def main():
    test_rejects_delete()
    test_rejects_forbidden_table()
    test_rejects_ai_table()
    test_accepts_whitelist_select()
    test_enforce_limit_appends()
    test_enforce_limit_caps_large()
    print("test_nl2sql_executor: ok")


if __name__ == "__main__":
    main()
