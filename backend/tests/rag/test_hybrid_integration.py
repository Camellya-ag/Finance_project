"""混合检索集成路径，外部服务和数据库均使用替身。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

import app.ai.rag.retrieval.retriever as module
from app.ai.rag.contract import ALL_SCOPES, PUBLIC_ONLY, RetrievalHit
from app.ai.rag.retrieval.retriever import RagRetriever
from app.ai.rag.retrieval.vector_store import VectorHit
from app.ai.tracing import TraceRecorder, current_trace


class Embedder:
    fail = False
    query = ""

    async def embed_query(self, query):
        self.query = query
        if self.fail:
            raise RuntimeError("模拟失败")
        return [1.0]


class Store:
    fail = False
    scopes = None

    async def search(self, collection, vector, *, limit, access_scopes, timeout_s):
        self.scopes = access_scopes
        if self.fail:
            raise RuntimeError("模拟失败")
        return [
            VectorHit("向量正文甲", 0.9, 1, "公开", {"chunk_index": 0}),
            VectorHit("向量正文乙", 0.8, 2, "内部", {"chunk_index": 0}),
            VectorHit("无效正文", 0.95, 3, "公开", {"chunk_index": 0}),
        ]


class Reranker:
    fail = False
    query = ""
    documents = None

    async def rerank(self, query, documents):
        self.query, self.documents = query, documents
        if self.fail:
            raise RuntimeError("模拟失败")
        return [0.6 if "甲" in text else 0.9 for text in documents]


@asynccontextmanager
async def session():
    yield None


@pytest.fixture
def setup(monkeypatch):
    embedder, store, reranker = Embedder(), Store(), Reranker()
    calls = []

    async def keywords(db, query, *, collections, top_k, access_scopes):
        calls.append((query, collections, access_scopes))
        hits = [RetrievalHit("关键词正文", None, "文件", 4, "标题", "faq")]
        if "内部" in access_scopes:
            hits.append(RetrievalHit("内部正文", None, "内部", 2, "标题", "faq"))
        return hits

    async def active(ids):
        return {i: SimpleNamespace(id=i, source_file="文件", title="标题") for i in ids if i != 3}

    monkeypatch.setattr(module, "keyword_search", keywords)
    retriever = RagRetriever(embedder, store, session, reranker=reranker, rerank_enabled=True)
    monkeypatch.setattr(retriever, "_active_sources", active)
    return retriever, embedder, store, reranker, calls


async def test_rerank_scopes_status_mask_and_trace(setup):
    retriever, embedder, store, reranker, calls = setup
    trace = TraceRecorder("test")
    token = current_trace.set(trace)
    try:
        result = await retriever.retrieve("电话13812345678，产品如何", collection="faq", access_scopes=PUBLIC_ONLY)
    finally:
        current_trace.reset(token)
    assert result.degraded == [] and not result.below_threshold
    assert result.hits[0].content == "关键词正文" and result.hits[0].score is None
    assert result.hits[0].rerank_score == 0.9
    assert all(hit.source_id not in (2, 3) for hit in result.hits)
    assert store.scopes == ["公开"] and calls[0][2] == ["公开"]
    assert "13812345678" not in reranker.query and reranker.query == embedder.query
    assert {span["name"] for span in trace.spans} >= {"知识检索", "关键词召回", "融合", "重排"}
    assert all(span["parent_id"] == trace.spans[0]["id"] for span in trace.spans[1:])
    staff = await retriever.retrieve("产品", collection="faq", access_scopes=ALL_SCOPES)
    assert any(hit.source_id == 2 for hit in staff.hits)


async def test_default_rerank_disabled_uses_rrf_and_vector_threshold(setup):
    retriever, _, _, reranker, _ = setup
    retriever._rerank_enabled = False
    result = await retriever.retrieve("产品", collection="faq", top_k=2)
    assert [hit.content for hit in result.hits] == ["向量正文甲", "关键词正文"]
    assert reranker.documents is None and not result.degraded
    # 关键词命中不能代替达到阈值的向量命中。
    result = await retriever.retrieve("产品", collection="faq", min_score=0.99)
    assert result.below_threshold and result.hits == [] and reranker.documents is None


async def test_rerank_failure_falls_back_to_rrf(setup):
    retriever, _, _, reranker, _ = setup
    reranker.fail = True
    result = await retriever.retrieve("产品", collection="faq")
    assert result.degraded == ["rerank"] and not result.below_threshold
    assert result.hits[0].content == "向量正文甲"


async def test_embedding_failure_keywords_are_reranked(setup):
    retriever, embedder, _, reranker, _ = setup
    embedder.fail = True
    result = await retriever.retrieve("产品", collection="faq")
    assert result.degraded == ["embedding"] and result.hits[0].score is None
    assert result.hits[0].rerank_score == 0.9 and reranker.documents == ["关键词正文"]


async def test_milvus_and_rerank_failures_keep_keyword_order(setup):
    retriever, _, store, reranker, _ = setup
    store.fail = reranker.fail = True
    result = await retriever.retrieve("产品", collection="faq")
    assert result.degraded == ["milvus", "rerank"] and result.hits[0].content == "关键词正文"


async def test_keyword_failure_keeps_vector_results(setup, monkeypatch):
    retriever, _, _, _, _ = setup

    async def fail(*args, **kwargs):
        raise RuntimeError("模拟失败")

    monkeypatch.setattr(module, "keyword_search", fail)
    result = await retriever.retrieve("产品", collection="faq")
    assert result.degraded == [] and [hit.source_id for hit in result.hits] == [1]


async def test_disabled_switch_uses_old_flow(setup):
    retriever, _, _, reranker, calls = setup
    retriever._hybrid_enabled = False
    result = await retriever.retrieve("产品", collection="faq")
    assert not result.degraded and calls == [] and reranker.documents is None
    assert [hit.source_id for hit in result.hits] == [1, 2]


async def test_rerank_threshold_rejects_low_scores(setup):
    retriever, _, _, reranker, _ = setup

    async def low_scores(query, documents):
        return [0.01] * len(documents)

    reranker.rerank = low_scores
    result = await retriever.retrieve("产品", collection="faq")
    assert result.below_threshold and result.hits == [] and result.degraded == []


async def test_rerank_failure_preserves_vector_threshold(setup):
    retriever, _, _, reranker, _ = setup
    reranker.fail = True
    result = await retriever.retrieve("产品", collection="faq", min_score=0.99)
    assert result.below_threshold and result.hits == [] and result.degraded == ["rerank"]


async def test_min_score_only_prescreens_vector_candidates(setup):
    retriever, _, _, _, _ = setup
    result = await retriever.retrieve("产品", collection="faq", min_score=0.95)
    assert [hit.content for hit in result.hits] == ["关键词正文"]
