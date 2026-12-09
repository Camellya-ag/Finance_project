"""KnowledgeRetriever（LangChain BaseRetriever 包装）：命中、低于阈值返回空、降级标记、访问范围透传（OQ-39）。

前半部分用记录调用的假 Retriever 测包装本身；后半部分接真实 RagRetriever（内存向量库 + 测试事务），
确认阈值、降级、访问范围仍由原实现决定。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest
from langchain_core.documents import Document
from langchain_core.runnables import RunnableLambda
from sqlalchemy import text

from app.ai.rag.contract import ALL_SCOPES, PUBLIC_ONLY, RetrievalHit, RetrievalResult, set_retriever
from app.ai.rag.retrieval.langchain_retriever import KnowledgeRetriever
from tests.rag.conftest import make_retriever, make_service


def _hit(score: float | None = 0.91, chunk_index: int | None = 0) -> RetrievalHit:
    return RetrievalHit(
        content="申购后 T+1 确认份额。",
        score=score,
        source="高频问答对.txt",
        source_id=7,
        title="申购确认",
        collection="faq",
        chunk_index=chunk_index,
    )


class ScriptedRetriever:
    def __init__(self, result: RetrievalResult) -> None:
        self.result = result
        self.calls: list[dict] = []

    async def retrieve(self, query, *, collection=None, top_k=None, min_score=None, access_scopes=PUBLIC_ONLY):
        self.calls.append({"query": query, "collection": collection, "top_k": top_k, "min_score": min_score, "access_scopes": access_scopes})
        return self.result


async def test_hits_become_documents_with_metadata():
    inner = ScriptedRetriever(RetrievalResult(hits=[_hit()]))
    docs = await KnowledgeRetriever(retriever=inner, collection="faq").ainvoke("申购后多久确认")
    assert docs == [
        Document(
            id="faq:7:0",
            page_content="申购后 T+1 确认份额。",
            metadata={
                "score": 0.91,
                "source": "高频问答对.txt",
                "title": "申购确认",
                "source_id": 7,
                "collection": "faq",
                "chunk_index": 0,
                "doc_key": "",
                "version": "",
                "access_scope": "公开",
                "degraded": [],
            },
        )
    ]
    assert inner.calls == [{"query": "申购后多久确认", "collection": "faq", "top_k": None, "min_score": None, "access_scopes": PUBLIC_ONLY}]


async def test_below_threshold_returns_empty_and_asearch_keeps_flag():
    inner = ScriptedRetriever(RetrievalResult(hits=[], below_threshold=True))
    r = KnowledgeRetriever(retriever=inner)
    assert await r.ainvoke("今天天气") == []
    docs, result = await r.asearch("今天天气")
    assert docs == [] and result.below_threshold is True


async def test_degraded_reason_is_in_metadata():
    inner = ScriptedRetriever(RetrievalResult(hits=[_hit(score=None, chunk_index=None)], degraded=["milvus"]))
    [doc] = await KnowledgeRetriever(retriever=inner).ainvoke("申购")
    assert doc.metadata["degraded"] == ["milvus"]
    assert doc.metadata["score"] is None and doc.id is None


async def test_scopes_and_per_call_overrides_are_passed_through():
    inner = ScriptedRetriever(RetrievalResult(hits=[]))
    r = KnowledgeRetriever(retriever=inner, collection="policy", access_scopes=ALL_SCOPES, top_k=2, min_score=0.5)
    await r.ainvoke("适当性")
    await r.ainvoke("适当性", collection="product", top_k=1, access_scopes={"公开"})
    assert inner.calls[0] == {"query": "适当性", "collection": "policy", "top_k": 2, "min_score": 0.5, "access_scopes": ALL_SCOPES}
    assert inner.calls[1] == {"query": "适当性", "collection": "product", "top_k": 1, "min_score": 0.5, "access_scopes": frozenset({"公开"})}
    with pytest.raises(TypeError):
        await r.asearch("x", bogus=1)


async def test_uses_registered_retriever_and_works_in_lcel():
    inner = ScriptedRetriever(RetrievalResult(hits=[_hit()]))
    set_retriever(inner)
    try:
        chain = KnowledgeRetriever(collection="faq") | RunnableLambda(lambda docs: [d.metadata["source"] for d in docs])
        assert await chain.ainvoke("申购") == ["高频问答对.txt"]
    finally:
        set_retriever(None)


# ---------------------------------------------------------------------------
# 接真实 RagRetriever（内存向量库），阈值、降级、访问范围由原实现决定
# ---------------------------------------------------------------------------
FAQ_TEXT = "基金申购后多久确认?\t交易日15:00前提交的申购申请，T+1日确认份额。\n公司的客服电话是多少?\t客户服务热线为400-XXX-XXXX。\n"
FAQ_QUERY = "基金申购后多久确认?\n问：基金申购后多久确认?\n答：交易日15:00前提交的申购申请，T+1日确认份额。"


@pytest.fixture
async def db_session(db_session):
    """同 test_retrieval.py：本测试事务里先把真实知识文档藏起来，随事务回滚恢复。"""
    await db_session.execute(
        text(
            "UPDATE fin_knowledge_meta SET doc_key = CONCAT('zz-real-', id), status = '过期' "
            "WHERE doc_key NOT LIKE 'zz-real-%'"
        )
    )
    yield db_session


@pytest.fixture
async def seeded(db_session, embedder, mem_store, storage, redis_knowledge):
    import uuid

    svc = make_service(db_session, embedder, mem_store, storage, redis_knowledge)

    async def put(data: str, ktype: str, scope: str | None, filename: str):
        return await svc.upload(
            filename=filename,
            data=data.encode(),
            knowledge_type=ktype,
            uploaded_by=None,
            doc_key="t-" + uuid.uuid4().hex[:10],
            title=None,
            access_scope=scope,
            create_if_missing=True,
        )

    faq = await put(FAQ_TEXT, "FAQ", None, "高频问答对.txt")
    internal = await put("## 内部口径\n内部口径：大额转账的复核要求由合规部解释。", "操作指南", "内部", "内部.md")
    return faq, internal


@pytest.mark.db
async def test_real_retriever_hit_threshold_scope_and_degrade(seeded, db_session, embedder, mem_store):
    faq, _ = seeded
    r = KnowledgeRetriever(retriever=make_retriever(db_session, embedder, mem_store), collection="faq")

    [top, *_] = await r.ainvoke(FAQ_QUERY)
    assert top.metadata["source_id"] == faq.id and top.metadata["score"] == pytest.approx(1.0, abs=1e-4)
    assert top.metadata["degraded"] == [] and top.metadata["collection"] == "faq"

    docs, result = await r.asearch("今天天气怎么样呢")
    assert docs == [] and result.below_threshold

    internal_query = "内部口径：大额转账的复核要求由合规部解释。"
    public = await r.ainvoke(internal_query, collection=None)
    staff = await r.ainvoke(internal_query, collection=None, access_scopes=ALL_SCOPES)
    assert all(d.metadata["source"] != "内部.md" for d in public)
    assert any(d.metadata["source"] == "内部.md" for d in staff)

    mem_store.fail = True
    degraded = await r.ainvoke("基金申购后多久确认")
    # OQ-47：关键词降级命中的 score 是命中词覆盖率的 0–1 相对相关度（与向量分不同源），不再是 None
    assert degraded and all(
        d.metadata["degraded"] == ["milvus"] and isinstance(d.metadata["score"], float) and 0 < d.metadata["score"] <= 1
        for d in degraded
    )
