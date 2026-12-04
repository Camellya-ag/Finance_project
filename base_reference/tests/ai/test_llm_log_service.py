"""llm 日志读取自检（使用临时目录，不依赖真实 logs/llm）。"""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import app.ai.llm.log_service as mod
from app.ai.llm.log_service import LlmLogService
from app.core.exceptions.errors import BusinessError


class LlmLogServiceTests(unittest.TestCase):
    def test_read_matching_lines(self) -> None:
        with TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "llm"
            log_dir.mkdir()
            rid = "abc123def456"
            log_dir.joinpath("2026年11月04日.log").write_text(
                f"line without id\n2026-11-04 | INFO | {rid} | app.llm | x | deepseek start\n",
                encoding="utf-8",
            )
            with patch.object(mod, "_LLM_LOG_DIR", log_dir):
                lines = LlmLogService().get_lines_by_request_id(rid)
            self.assertEqual(len(lines), 1)
            self.assertIn(rid, lines[0])

    def test_rejects_invalid_id(self) -> None:
        with TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            with patch.object(mod, "_LLM_LOG_DIR", log_dir):
                with self.assertRaises(BusinessError) as ctx:
                    LlmLogService().get_lines_by_request_id("bad id")
            self.assertEqual(ctx.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
