"""Retriever 实现（满足 contract.py，架构 4.9）。

流程：脱敏 → Embedding（超时 EMBEDDING_TIMEOUT_SECONDS）→ 各集合并发搜 Milvus（总超时 MILVUS_TIMEOUT_SECONDS）
→ 过滤阈值 → 用 fin_knowledge_meta 复核 source_id 的状态仍是"有效" → 合并按分数排序、截取 TopK。
Embedding 失败转关键词降级（degraded=["embedding"]），Milvus 超时或出错同理（degraded=["milvus"]）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from collections.abc import Collection as _Collection
from contextlib import AbstractAsyncContextManager

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.contract import (
    PUBLIC_ONLY,
    AccessScope,
    CollectionName,
    RetrievalHit,
    RetrievalResult,
)
from app.ai.rag.embeddings.base import Embedder
from app.ai.rag.retrieval.config import ALL_COLLECTIONS, MERGED_DEFAULT_TOP_K, SPECS
from app.ai.rag.retrieval.keyword import keyword_search
from app.ai.rag.retrieval.vector_store import VectorHit, VectorStore
from app.ai.tracing import trace_span
from app.core.config import Settings, get_settings
from app.core.mask import PlaceholderMasker, mask_name
from app.model.entities import FinKnowledgeMeta

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
_VALID_SCOPES = {"公开", "内部"}


def _default_session_factory() -> AbstractAsyncContextManager[AsyncSession]:
    from app.core.database import get_sessionmaker

    return get_sessionmaker()()


class RagRetriever:
    def __init__(
        self,
        embedder: Embedder,
        store: VectorStore,
        session_factory: SessionFactory = _default_session_factory,
        settings: Settings | None = None,
    ) -> None:
        self._embedder = embedder
        self._store = store
        self._session = session_factory
        self._s = settings or get_settings()

    async def retrieve(
        self,
        query: str,
        *,
        collection: CollectionName | None = None,
        top_k: int | None = None,
        min_score: float | None = None,
        access_scopes: _Collection[AccessScope] = PUBLIC_ONLY,
    ) -> RetrievalResult:
        spec = SPECS.get(collection) if collection else None
        with trace_span("知识检索", "retrieval", {
            "collection": collection,
            "top_k": top_k if top_k is not None else (spec.top_k if spec else MERGED_DEFAULT_TOP_K),
            "min_score": min_score if min_score is not None else (spec.min_score if spec else None),
        }) as attrs:
            result = await self._retrieve(query, collection=collection, top_k=top_k,
                                          min_score=min_score, access_scopes=access_scopes)
            attrs["keyword_fallback"] = bool(result.degraded)
            attrs["hits"] = [{"title": mask_name(hit.title), "score": hit.score, "source_id": hit.source_id}
                             for hit in result.hits]
            return result

    async def _retrieve(
        self, query: str, *, collection: CollectionName | None, top_k: int | None,
        min_score: float | None, access_scopes: _Collection[AccessScope],
    ) -> RetrievalResult:
        started = time.perf_counter()
        scopes = sorted(s for s in set(access_scopes) if s in _VALID_SCOPES)
        collections: tuple[CollectionName, ...] = (collection,) if collection else ALL_COLLECTIONS
        if collection is not None and collection not in SPECS:
            raise ValueError(f"未知集合: {collection}")
        if top_k is not None and top_k < 1:
            raise ValueError("top_k 必须大于 0")
        if not query or not query.strip() or not scopes:
            return RetrievalResult(hits=[], below_threshold=True, elapsed_ms=_ms(started))

        masked = PlaceholderMasker().mask(query.strip())

        try:
            vector = await asyncio.wait_for(
                self._embedder.embed_query(masked), timeout=self._s.EMBEDDING_TIMEOUT_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 - Embedding 的任何失败都降级
            return await self._degrade("embedding", exc, masked, collections, top_k, scopes, started)

        try:
            candidates = await asyncio.wait_for(
                asyncio.gather(*[self._search_one(c, vector, top_k, min_score, scopes) for c in collections]),
                timeout=self._s.MILVUS_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - Milvus 的任何失败都降级
            return await self._degrade("milvus", exc, masked, collections, top_k, scopes, started)

        # 通过阈值的候选统一复核一次状态（一次 MySQL 查询），再按集合截取 TopK、合并排序
        ids = {h.source_id for part in candidates for _, _, h in part}
        active = await self._active_sources(ids) if ids else {}
        hits: list[RetrievalHit] = []
        for part in candidates:
            kept = [(c, k, h) for c, k, h in part if h.source_id in active]
            hits.extend(self._to_hit(h, c, active[h.source_id]) for c, _, h in kept[: kept[0][1] if kept else 0])
        hits.sort(key=lambda h: (h.score is None, -(h.score or 0.0)))
        if collection is None:
            hits = hits[: top_k or MERGED_DEFAULT_TOP_K]
        return RetrievalResult(hits=hits, below_threshold=not hits, elapsed_ms=_ms(started))

    # ------------------------------------------------------------ 内部
    async def _search_one(
        self,
        collection: CollectionName,
        vector: list[float],
        top_k: int | None,
        min_score: float | None,
        scopes: list[str],
    ) -> list[tuple[CollectionName, int, VectorHit]]:
        """搜一个集合，返回通过阈值的候选 (集合, 该集合的 TopK, 命中)，按分数降序。"""
        spec = SPECS[collection]
        k = top_k or spec.top_k
        threshold = spec.min_score if min_score is None else min_score
        # 多取一些：版本切换的间隙里，过期版本或草稿的向量还没删，会占位
        raw = await self._store.search(
            collection,
            vector,
            limit=k * 2 + 2,
            access_scopes=scopes,
            timeout_s=self._s.MILVUS_TIMEOUT_SECONDS,
        )
        return [(collection, k, h) for h in sorted(raw, key=lambda x: -x.score) if h.score >= threshold]

    async def _active_sources(self, ids: set[int]) -> dict[int, FinKnowledgeMeta]:
        async with self._session() as db:
            rows = await db.scalars(
                select(FinKnowledgeMeta).where(FinKnowledgeMeta.id.in_(ids), FinKnowledgeMeta.status == "有效")
            )
            return {m.id: m for m in rows}

    @staticmethod
    def _to_hit(h: VectorHit, collection: CollectionName, meta: FinKnowledgeMeta) -> RetrievalHit:
        md = h.metadata or {}
        chunk_index = md.get("chunk_index")
        return RetrievalHit(
            content=h.content,
            score=round(h.score, 6),
            source=meta.source_file,
            source_id=meta.id,
            title=str(md.get("title") or meta.title),
            collection=collection,
            chunk_index=int(chunk_index) if chunk_index is not None else None,
        )

    async def _degrade(
        self,
        reason: str,
        exc: BaseException,
        masked_query: str,
        collections: tuple[CollectionName, ...],
        top_k: int | None,
        scopes: list[str],
        started: float,
    ) -> RetrievalResult:
        logger.warning("RAG 检索降级 degraded=%s cause=%s", reason, type(exc).__name__)
        limit = top_k or (SPECS[collections[0]].top_k if len(collections) == 1 else MERGED_DEFAULT_TOP_K)
        async with self._session() as db:
            hits = await keyword_search(db, masked_query, collections=collections, top_k=limit, access_scopes=scopes)
        return RetrievalResult(hits=hits, below_threshold=not hits, degraded=[reason], elapsed_ms=_ms(started))


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
