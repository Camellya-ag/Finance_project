"""长文档切片（FR-101）：约 512 token 一块，相邻块重叠 64 token，保留标题路径。

2026-12-05 按 OQ-39 改用 LangChain 切分器：
1. `MarkdownHeaderTextSplitter` 按 Markdown 标题（# 到 ######）分章节，标题行不进正文，
   各级标题从元数据拼出 title_path。它默认跳过围栏代码块，代码块里的 # 不会当标题。
   切片不跨章节，所以 title_path 对整块都成立。
2. 每个章节正文再用 `RecursiveCharacterTextSplitter.from_tiktoken_encoder`
   （cl100k_base，chunk_size/overlap 即 chunk_tokens/overlap_tokens）切，
   分隔符中文优先，句号等句末标点保留在上一块末尾（keep_separator="end"）；
   单句超长时一路退到按字符硬切，保证每块不超过 chunk_tokens。
token 数用 tiktoken cl100k_base 计（架构与需求指定）。已入库的向量不受影响，只影响新上传文档。
"""

from __future__ import annotations

from functools import lru_cache

import tiktoken
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

from app.ai.rag.chunking.models import Chunk

_HEADERS_TO_SPLIT_ON = [("#" * level, f"h{level}") for level in range(1, 7)]
_SEPARATORS = ["\n\n", "\n", "。", "！", "？", "；", "!", "?", ";", "，", " ", ""]


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    return len(_encoding().encode(text, disallowed_special=()))


def _title_path(metadata: dict[str, str], doc_title: str) -> tuple[str, ...]:
    """按 h1..h6 顺序从元数据拼标题路径；文档没有标题时退回文档标题。"""
    path = tuple(metadata[f"h{level}"] for level in range(1, 7) if metadata.get(f"h{level}"))
    return path or ((doc_title,) if doc_title else ())


def chunk_document(text: str, doc_title: str = "", *, chunk_tokens: int = 512, overlap_tokens: int = 64) -> list[Chunk]:
    header_splitter = MarkdownHeaderTextSplitter(_HEADERS_TO_SPLIT_ON)  # strip_headers=True：标题行只进路径
    body_splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
        encoding_name="cl100k_base",
        chunk_size=chunk_tokens,
        chunk_overlap=overlap_tokens,
        separators=_SEPARATORS,
        keep_separator="end",
    )
    chunks: list[Chunk] = []
    for section in header_splitter.split_text(text):
        path = _title_path(section.metadata, doc_title)
        for content in body_splitter.split_text(section.page_content):
            if not content.strip():
                continue
            chunks.append(
                Chunk(index=len(chunks), content=content, title=path[-1] if path else doc_title, title_path=path)
            )
    return chunks
