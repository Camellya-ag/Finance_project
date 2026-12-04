"""SSE 按句缓冲与脱敏（架构 4.10，API 2.3，FR-805）。

SentenceBuffer 收下 LLM 输出的任意分块，遇到句末标点、换行或缓冲满 64 字时，对缓冲区脱敏后发出，
并且始终保留末尾 20 个字符（比 19 位银行卡号还长）等下一块拼上后再判断，所以跨分块的手机号、卡号也能识别。

- 保留区不会落在一串数字或字母的中间（切点向左挪到不连续的位置），所以不会把一个号码拆成两半各自漏过脱敏。
- mask_text 不改变长度，所以按脱敏后文本的位置切分、剩余部分保留原文，下一轮再整体脱敏。
- finish() 发出剩余内容。若整个回答还没发过任何分块，会把剩余内容拆成至少 2 段（FR-805 要求至少 2 个 delta）。
"""

from __future__ import annotations

import json
from typing import Any

from app.core.mask import mask_text

HOLD_BACK_CHARS = 20
MAX_BUFFER_CHARS = 64
_SENTENCE_END = set("。！？!?；;\n")


def _is_word_char(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


class SentenceBuffer:
    def __init__(self, hold_back: int = HOLD_BACK_CHARS, max_chars: int = MAX_BUFFER_CHARS) -> None:
        self._buf = ""
        self._hold = hold_back
        self._max = max_chars
        self.emitted = 0  # 已发出的分块数

    def _safe_cut(self, cut: int) -> int:
        """切点向左挪，直到不落在一串连续的数字或字母中间。"""
        while 0 < cut < len(self._buf) and _is_word_char(self._buf[cut - 1]) and _is_word_char(self._buf[cut]):
            cut -= 1
        return cut

    def feed(self, text: str) -> list[str]:
        if not text:
            return []
        self._buf += text
        if len(self._buf) < self._max and not any(c in _SENTENCE_END for c in text):
            return []
        cut = self._safe_cut(len(self._buf) - self._hold)
        if cut <= 0:
            return []
        masked = mask_text(self._buf) or ""
        out, self._buf = masked[:cut], self._buf[cut:]
        self.emitted += 1
        return [out]

    def finish(self) -> list[str]:
        if not self._buf:
            return []
        masked = mask_text(self._buf) or ""
        self._buf = ""
        pieces = [masked]
        if self.emitted == 0 and len(masked) >= 2:
            pieces = _split_in_two(masked)
        self.emitted += len(pieces)
        return pieces


def _split_in_two(text: str) -> list[str]:
    """在靠近中间的句末标点处拆成两段；没有标点就在中间拆（避开数字串内部）。"""
    mid = len(text) // 2
    best = -1
    for i, ch in enumerate(text[:-1]):
        if ch in _SENTENCE_END or ch in "，,、":
            if best == -1 or abs(i + 1 - mid) < abs(best - mid):
                best = i + 1
    cut = best if best > 0 else mid
    while 0 < cut < len(text) and _is_word_char(text[cut - 1]) and _is_word_char(text[cut]):
        cut -= 1
    if cut <= 0:
        return [text]
    return [text[:cut], text[cut:]]


def sse_event(event: str | None, data: Any) -> bytes:
    """一个 SSE 事件。data 为 dict 时序列化为 JSON（不转义中文）；为字符串时原样输出（如 [DONE]）。"""
    payload = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    head = f"event: {event}\n" if event else ""
    return f"{head}data: {payload}\n\n".encode()
