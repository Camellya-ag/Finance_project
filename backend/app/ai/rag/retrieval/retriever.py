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
from dataclasses import replace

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
from app.ai.rag.retrieval import config as hybrid_config
from app.ai.rag.retrieval.config import ALL_COLLECTIONS, MERGED_DEFAULT_TOP_K, SPECS
from app.ai.rag.retrieval.hybrid import rrf_fuse
from app.ai.rag.retrieval.keyword import keyword_search
from app.ai.rag.retrieval.reranker import DashScopeReranker, Reranker
from app.ai.rag.retrieval.vector_store import VectorHit, VectorStore
from app.ai.tracing import trace_span
from app.core.config import Settings, get_settings
from app.core.mask import PlaceholderMasker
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
        *,
        reranker: Reranker | None = None,
        hybrid_enabled: bool | None = None,
        rerank_enabled: bool | None = None,
    ) -> None:
        self._embedder = embedder
        self._store = store
        self._session = session_factory
        self._s = settings or get_settings()
        self._reranker = reranker or DashScopeReranker(self._s)
        self._hybrid_enabled = hybrid_config.HYBRID_ENABLED if hybrid_enabled is None else hybrid_enabled
        self._rerank_enabled = hybrid_config.RERANK_ENABLED if rerank_enabled is None else rerank_enabled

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
            attrs["keyword_fallback"] = any(reason in ("embedding", "milvus") for reason in result.degraded)
            attrs["degraded"] = list(result.degraded)
            attrs["elapsed_ms"] = result.elapsed_ms
            attrs["hit_count"] = len(result.hits)
            attrs["hits"] = [{"title": hit.title, "score": hit.score, "source_id": hit.source_id,
                              "collection": hit.collection, "chunk_index": hit.chunk_index,
                              "snippet": (hit.content or "")[:80]}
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
        if self._hybrid_enabled:
            return await self._retrieve_hybrid(masked, collections, top_k, min_score, scopes, started)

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

    async def _retrieve_hybrid(
        self, query: str, collections: tuple[CollectionName, ...], top_k: int | None,
        min_score: float | None, scopes: list[str], started: float,
    ) -> RetrievalResult:
        degraded: list[str] = []
        vector_hits: list[RetrievalHit] = []
        vector_failed = False
        with trace_span("向量召回", "retrieval") as vattrs:
            try:
                vector = await asyncio.wait_for(
                    self._embedder.embed_query(query), timeout=self._s.EMBEDDING_TIMEOUT_SECONDS
                )
            except Exception as exc:  # noqa: BLE001 - 外部服务失败须降级
                degraded.append("embedding")
                vector_failed = True
                vattrs["status"] = "error"
                vattrs["error"] = f"embedding {type(exc).__name__}"
                logger.warning("RAG 检索降级 degraded=embedding cause=%s", type(exc).__name__)
            else:
                try:
                    parts = await asyncio.wait_for(
                        asyncio.gather(*[
                            self._store.search(
                                collection, vector, limit=hybrid_config.VECTOR_CANDIDATES_PER_COLLECTION,
                                access_scopes=scopes, timeout_s=self._s.MILVUS_TIMEOUT_SECONDS,
                            ) for collection in collections
                        ]),
                        timeout=self._s.MILVUS_TIMEOUT_SECONDS,
                    )
                except Exception as exc:  # noqa: BLE001 - 外部服务失败须降级
                    degraded.append("milvus")
                    vector_failed = True
                    vattrs["status"] = "error"
                    vattrs["error"] = f"milvus {type(exc).__name__}"
                    logger.warning("RAG 检索降级 degraded=milvus cause=%s", type(exc).__name__)
                else:
                    raw = [
                        (collection, hit)
                        for collection, part in zip(collections, parts, strict=True)
                        for hit in part
                        if hit.access_scope in scopes and (min_score is None or hit.score >= min_score)
                    ]
                    active = await self._active_sources({hit.source_id for _, hit in raw}) if raw else {}
                    vector_hits = [self._to_hit(hit, collection, active[hit.source_id])
                                   for collection, hit in raw if hit.source_id in active]
                    vector_hits.sort(key=lambda hit: -(hit.score if hit.score is not None else 0.0))
                    vattrs["collections"] = list(collections)
                    vattrs["candidate_count"] = len(vector_hits)
                    vattrs["top"] = [{"source_id": hit.source_id, "score": hit.score,
                                      "title": hit.title} for hit in vector_hits[:5]]

        keyword_hits: list[RetrievalHit] = []
        with trace_span("关键词召回", "retrieval", {"degraded": vector_failed}) as attrs:
            try:
                async with self._session() as db:
                    keyword_hits = await keyword_search(
                        db, query, collections=collections, top_k=hybrid_config.KEYWORD_CANDIDATES,
                        access_scopes=scopes,
                    )
                active = await self._active_sources({hit.source_id for hit in keyword_hits}) if keyword_hits else {}
                keyword_hits = [hit for hit in keyword_hits if hit.source_id in active]
            except Exception as exc:  # noqa: BLE001 - 关键词故障不影响向量结果
                logger.warning("关键词召回失败 cause=%s", type(exc).__name__)
                attrs["status"] = "error"
            attrs["candidate_count"] = len(keyword_hits)
            attrs["top"] = [{"source_id": hit.source_id, "score": hit.score,
                             "title": hit.title} for hit in keyword_hits[:5]]

        with trace_span("融合", "retrieval", {"degraded": vector_failed}) as attrs:
            fused = rrf_fuse(vector_hits, keyword_hits, k=hybrid_config.RRF_K)
            attrs["candidate_count"] = len(fused)
            attrs["vector_candidates"] = len(vector_hits)
            attrs["keyword_candidates"] = len(keyword_hits)
            attrs["rrf_k"] = hybrid_config.RRF_K
            attrs["top"] = [{"source_id": hit.source_id, "score": hit.score,
                             "title": hit.title,
                             "snippet": (hit.content or "")[:80]} for hit in fused[:5]]
        limit = top_k or (SPECS[collections[0]].top_k if len(collections) == 1 else MERGED_DEFAULT_TOP_K)
        if not fused:
            return RetrievalResult(hits=[], below_threshold=True, degraded=degraded, elapsed_ms=_ms(started))

        fallback_ok = bool(keyword_hits) if vector_failed else any(
            hit.score is not None
            and hit.score >= (min_score if min_score is not None else SPECS[hit.collection].min_score)
            for hit in vector_hits
        )
        if not self._rerank_enabled:
            return RetrievalResult(hits=fused[:limit] if fallback_ok else [], below_threshold=not fallback_ok,
                                   degraded=degraded, elapsed_ms=_ms(started))

        candidates = fused[:hybrid_config.RERANK_MAX_CANDIDATES]
        with trace_span("重排", "retrieval", {
            "candidate_count": len(candidates),
            "before": [{"source_id": hit.source_id} for hit in candidates[:3]],
        }) as attrs:
            try:
                scores = await asyncio.wait_for(
                    self._reranker.rerank(query, [hit.content for hit in candidates]),
                    timeout=hybrid_config.RERANK_TIMEOUT_SECONDS,
                )
                if len(scores) != len(candidates):
                    raise ValueError("重排结果数量不符")
                ranked = [replace(hit, rerank_score=score) for hit, score in zip(candidates, scores, strict=True)]
                ranked.sort(key=lambda hit: -(hit.rerank_score if hit.rerank_score is not None else 0.0))
                attrs["after"] = [{"source_id": hit.source_id} for hit in ranked[:3]]
                attrs["degraded"] = False
            except Exception as exc:  # noqa: BLE001 - 重排故障退回 RRF
                logger.warning("重排降级 cause=%s", type(exc).__name__)
                attrs["status"] = "error"
                attrs["degraded"] = True
                degraded.append("rerank")
                return RetrievalResult(hits=fused[:limit] if fallback_ok else [], below_threshold=not fallback_ok,
                                       degraded=degraded, elapsed_ms=_ms(started))
        passed = ranked[0].rerank_score is not None and ranked[0].rerank_score >= hybrid_config.RERANK_SCORE_THRESHOLD
        return RetrievalResult(hits=ranked[:limit] if passed else [], below_threshold=not passed,
                               degraded=degraded, elapsed_ms=_ms(started))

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
            doc_key=getattr(meta, "doc_key", ""),
            version=getattr(meta, "version", ""),
            access_scope=getattr(meta, "access_scope", "公开"),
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
