"""流式 LLM 日志字段提取自检。"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.ai.llm.providers.deepseek import _StreamCapture, _merge_stream_sse_line


def main() -> None:
    capture = _StreamCapture()
    _merge_stream_sse_line(
        'data: {"model":"deepseek-flash","choices":[{"finish_reason":"stop"}],'
        '"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}',
        capture,
    )
    assert capture.resolved_model == "deepseek-flash"
    assert capture.finish_reason == "stop"
    assert capture.usage is not None
    assert capture.usage.total_tokens == 15
    print("test_stream_llm_log: ok")


if __name__ == "__main__":
    main()
