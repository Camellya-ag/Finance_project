"""降级检索：Milvus 超时或 Embedding 失败时，对 fin_knowledge_meta.content 做 LIKE 关键词匹配（架构 4.9）。

- 只查 status='有效'、access_scope 在允许范围内的文档，可限定集合。
- 从查询里抽关键词：中文取相邻两字、英文数字取整词，再加整句（短句时）。LIKE 的值参数化，% 和 _ 转义。
- 在命中文档里，围绕关键词出现的位置各取一个约 200 字的窗口，按窗口内命中的不同关键词数排序，
  取前 top_k 个不重叠的窗口。

分数口径：关键词命中没有向量相似度，用"窗口内命中的不同关键词数 / 抽取的关键词总数"作为 0–1 的
相对相关度（命中词覆盖越全分数越高），让引用来源的分值不再是 0.00；与向量分不同源，仅供展示和排序，
不参与向量阈值的过滤。
"""

from __future__ import annotations

import re
from collections.abc import Collection as _Collection

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.contract import CollectionName, RetrievalHit
from app.ai.rag.retrieval.config import ALL_COLLECTIONS, TABLE_TO_COLLECTION
from app.model.entities import FinKnowledgeMeta

SNIPPET_CHARS = 200
MAX_TERMS = 24
MAX_DOCS = 20

# 提问里常见、没有检索价值的字，抽词前换成空格
_STOP_CHARS = "的了吗呢吧啊么是有我你请问"
_STOP_TRANS = str.maketrans(dict.fromkeys(_STOP_CHARS, " "))
_CJK_RUN = re.compile(r"[一-鿿]+")
_WORD = re.compile(r"[A-Za-z0-9]{2,}")


def extract_terms(query: str) -> list[str]:
    q = query.strip().lower().translate(_STOP_TRANS)
    terms: list[str] = []

    def add(t: str) -> None:
        if t and t not in terms:
            terms.append(t)

    for run in _CJK_RUN.findall(q):
        if len(run) == 2:
            add(run)
        for i in range(len(run) - 1):
            add(run[i : i + 2])
    for w in _WORD.findall(q):
        add(w)
    return terms[:MAX_TERMS]


def _like_escape(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _windows(text: str, terms: list[str]) -> list[tuple[int, int, int]]:
    """返回 [(得分, 起点, 终点)]。每个关键词的第一次出现各生成一个以它为中心的窗口。"""
    lower = text.lower()
    half = SNIPPET_CHARS // 2
    out: list[tuple[int, int, int]] = []
    seen_starts: set[int] = set()
    for term in terms:
        pos = lower.find(term)
        if pos < 0:
            continue
        start = max(0, pos - half)
        end = min(len(text), start + SNIPPET_CHARS)
        start = max(0, end - SNIPPET_CHARS)
        if start in seen_starts:
            continue
        seen_starts.add(start)
        window = lower[start:end]
        out.append((sum(1 for t in terms if t in window), start, end))
    return out


async def keyword_search(
    db: AsyncSession,
    query: str,
    *,
    collections: _Collection[CollectionName],
    top_k: int,
    access_scopes: _Collection[str],
) -> list[RetrievalHit]:
    terms = extract_terms(query)
    if not terms or not access_scopes:
        return []
    table_names = [t for t, c in TABLE_TO_COLLECTION.items() if c in collections and c in ALL_COLLECTIONS]
    stmt = (
        select(FinKnowledgeMeta)
        .where(
            FinKnowledgeMeta.status == "有效",
            FinKnowledgeMeta.access_scope.in_(list(access_scopes)),
            FinKnowledgeMeta.milvus_collection.in_(table_names),
            or_(*[FinKnowledgeMeta.content.like(f"%{_like_escape(t)}%", escape="\\") for t in terms]),
        )
        .limit(MAX_DOCS)
    )
    docs = (await db.scalars(stmt)).all()
    min_matches = 2 if len(terms) >= 4 else 1

    candidates: list[tuple[int, FinKnowledgeMeta, int, int]] = []
    for doc in docs:
        for score, start, end in _windows(doc.content or "", terms):
            if score >= min_matches:
                candidates.append((score, doc, start, end))
    candidates.sort(key=lambda c: (-c[0], c[1].id, c[2]))

    hits: list[RetrievalHit] = []
    taken: dict[int, list[tuple[int, int]]] = {}
    for _score, doc, start, end in candidates:
        if any(start < e and s < end for s, e in taken.get(doc.id, [])):
            continue  # 与同文档已选的窗口重叠
        taken.setdefault(doc.id, []).append((start, end))
        hits.append(
            RetrievalHit(
                content=(doc.content or "")[start:end],
                score=round(min(1.0, _score / len(terms)), 6),
                source=doc.source_file,
                source_id=doc.id,
                title=doc.title,
                collection=TABLE_TO_COLLECTION[doc.milvus_collection],
                chunk_index=None,
                doc_key=doc.doc_key,
                version=doc.version,
                access_scope=doc.access_scope,
            )
        )
        if len(hits) >= top_k:
            break
    return hits
