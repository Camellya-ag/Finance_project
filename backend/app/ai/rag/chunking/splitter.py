"""长文档切片（FR-101）：约 512 token 一块，相邻块重叠 64 token，保留标题路径。

做法：
1. 按 Markdown 标题（# 到 ######，忽略代码块里的 #）把文档分成章节，章节带标题路径。
   切片不跨章节，所以 title_path 对整块都成立。
2. 章节正文先按空行分段，段落放得下就整段放，放不下再按句子（。！？；!?; 和换行）切，
   单句超长时按字符二分硬切，保证每块不超过 chunk_tokens。
3. 同一章节内相邻块之间，把上一块末尾不超过 overlap_tokens 的整句带进下一块。
token 数用 tiktoken cl100k_base 计（架构与需求指定）。
"""

from __future__ import annotations

import re
from functools import lru_cache

import tiktoken

from app.ai.rag.chunking.models import Chunk

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_SENTENCE_RE = re.compile(r"[^。！？；!?;\n]*(?:[。！？；!?;]+|\n|$)")


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    return len(_encoding().encode(text, disallowed_special=()))


def _split_sections(text: str, doc_title: str) -> list[tuple[tuple[str, ...], str]]:
    """返回 [(标题路径, 章节正文)]。标题行本身不进正文，只进路径。"""
    sections: list[tuple[tuple[str, ...], str]] = []
    stack: list[tuple[int, str]] = []
    body: list[str] = []
    in_fence = False

    def flush() -> None:
        content = "\n".join(body).strip()
        if content:
            path = tuple(t for _, t in stack) or ((doc_title,) if doc_title else ())
            sections.append((path, content))
        body.clear()

    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        m = None if in_fence else _HEADING_RE.match(line)
        if m:
            flush()
            level, title = len(m.group(1)), m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
        else:
            body.append(line)
    flush()
    return sections


def _hard_split(piece: str, limit: int) -> list[str]:
    """按字符切到每段不超过 limit 个 token。二分找每段的长度，不会切坏多字节字符。"""
    out: list[str] = []
    rest = piece
    while rest:
        if count_tokens(rest) <= limit:
            out.append(rest)
            break
        lo, hi = 1, len(rest)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if count_tokens(rest[:mid]) <= limit:
                lo = mid
            else:
                hi = mid - 1
        out.append(rest[:lo])
        rest = rest[lo:]
    return out


def _units(body: str, limit: int) -> list[str]:
    """把章节正文拆成不超过 limit token 的单元，每个单元自带结尾分隔符，拼起来还原正文。"""
    units: list[str] = []
    paragraphs = re.split(r"(\n\s*\n)", body)
    # re.split 带捕获组：偶数位是段落，奇数位是空行分隔符；把分隔符并回前一个段落
    merged: list[str] = []
    for i in range(0, len(paragraphs), 2):
        sep = paragraphs[i + 1] if i + 1 < len(paragraphs) else ""
        merged.append(paragraphs[i] + sep)
    for para in merged:
        if not para.strip():
            continue
        if count_tokens(para) <= limit:
            units.append(para)
            continue
        for sentence in _SENTENCE_RE.findall(para):
            if not sentence:
                continue
            if count_tokens(sentence) <= limit:
                units.append(sentence)
            else:
                units.extend(_hard_split(sentence, limit))
    return units


def _tail_overlap(units: list[str], overlap: int) -> list[str]:
    """上一块末尾不超过 overlap token 的整句。最后一句本身就超过时，退回按字符取尾部。"""
    tail: list[str] = []
    total = 0
    for u in reversed(units):
        t = count_tokens(u)
        if total + t > overlap:
            break
        tail.insert(0, u)
        total += t
    if not tail and units:
        last = units[-1]
        # 取最后 overlap token 以内的字符尾部
        lo, hi = 0, len(last)
        while lo < hi:
            mid = (lo + hi) // 2
            if count_tokens(last[mid:]) <= overlap:
                hi = mid
            else:
                lo = mid + 1
        piece = last[lo:]
        tail = [piece] if piece.strip() else []
    return tail


def _pack(units: list[str], limit: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    fresh = 0  # current 里不属于重叠部分的单元数
    for unit in units:
        candidate = "".join(current + [unit]).strip()
        if current and count_tokens(candidate) > limit:
            chunks.append("".join(current).strip())
            tail = _tail_overlap(current, overlap)
            # 重叠加新单元仍超限时放弃重叠，宁可不重叠也不超 512
            if tail and count_tokens("".join(tail + [unit]).strip()) > limit:
                tail = []
            current, fresh = tail, 0
        current.append(unit)
        fresh += 1
    if current and fresh:
        chunks.append("".join(current).strip())
    return [c for c in chunks if c]


def chunk_document(text: str, doc_title: str = "", *, chunk_tokens: int = 512, overlap_tokens: int = 64) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path, body in _split_sections(text, doc_title):
        for content in _pack(_units(body, chunk_tokens), chunk_tokens, overlap_tokens):
            chunks.append(
                Chunk(index=len(chunks), content=content, title=path[-1] if path else doc_title, title_path=path)
            )
    return chunks
