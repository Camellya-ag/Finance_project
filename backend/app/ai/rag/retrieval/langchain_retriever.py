"""把 RAG 检索包成 LangChain 检索器（OQ-39，架构 4.9）。

KnowledgeRetriever 继承 langchain_core.retrievers.BaseRetriever，内部只调用 contract.Retriever 协议的实现
（默认是启动时注册的 RagRetriever），把 RetrievalHit 转成 Document。阈值兜底、全部低于阈值时返回空、
Milvus 或 Embedding 失败时的关键词降级、访问范围（公开 / 内部）过滤，全部由原实现决定，这里不重复判断。

用法：

    retriever = KnowledgeRetriever(collection="faq", access_scopes=PUBLIC_ONLY)
    docs = await retriever.ainvoke("申购后多久确认")          # list[Document]，可直接放进 LCEL
    docs = await retriever.ainvoke("申购后多久确认", top_k=1)  # 单次覆盖 collection、top_k、min_score、access_scopes
    docs, result = await retriever.asearch("申购后多久确认")   # 同时拿到 RetrievalResult（below_threshold、degraded）

Document.page_content 是切片正文；metadata 字段：
- score：余弦相似度，关键词降级时为 None
- source：来源文件名；title：文档标题或切片标题路径；source_id：fin_knowledge_meta.id
- collection："faq" / "product" / "policy"；chunk_index：切片序号，降级时为 None
- degraded：本次检索的降级原因列表（"milvus" / "embedding"），没降级为 []

全部低于阈值时 ainvoke 返回空列表；需要区分"低于阈值"和"降级但没命中"时用 asearch。
只支持异步调用。
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForRetrieverRun, CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from pydantic import ConfigDict

from app.ai.rag.contract import (
    PUBLIC_ONLY,
    AccessScope,
    CollectionName,
    RetrievalHit,
    RetrievalResult,
    Retriever,
    get_retriever,
)

_OVERRIDABLE = ("collection", "top_k", "min_score", "access_scopes")


class KnowledgeRetriever(BaseRetriever):
    """contract.Retriever → LangChain BaseRetriever 的包装。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    retriever: Any = None  # contract.Retriever 的实现；None 时每次调用取 get_retriever()（便于测试替换）
    collection: CollectionName | None = None  # None：三个集合都查、合并排序
    top_k: int | None = None  # None：集合默认值
    min_score: float | None = None  # None：集合默认阈值
    access_scopes: frozenset[AccessScope] = PUBLIC_ONLY

    def _target(self) -> Retriever:
        return self.retriever if self.retriever is not None else get_retriever()

    async def asearch(self, query: str, **overrides: Any) -> tuple[list[Document], RetrievalResult]:
        """检索并返回 (Document 列表, 原始 RetrievalResult)。

        overrides 可覆盖 collection、top_k、min_score、access_scopes，其他参数名抛 TypeError。
        """
        unknown = set(overrides) - set(_OVERRIDABLE)
        if unknown:
            raise TypeError(f"不支持的检索参数: {sorted(unknown)}")
        params: dict[str, Any] = {name: getattr(self, name) for name in _OVERRIDABLE}
        params.update(overrides)
        scopes: Collection[AccessScope] = params.pop("access_scopes")
        result = await self._target().retrieve(query, access_scopes=frozenset(scopes), **params)
        return [hit_to_document(h, result) for h in result.hits], result

    async def _aget_relevant_documents(
        self, query: str, *, run_manager: AsyncCallbackManagerForRetrieverRun, **kwargs: Any
    ) -> list[Document]:
        docs, _ = await self.asearch(query, **kwargs)
        return docs

    def _get_relevant_documents(
        self, query: str, *, run_manager: CallbackManagerForRetrieverRun, **kwargs: Any
    ) -> list[Document]:
        raise NotImplementedError("KnowledgeRetriever 只支持异步调用（ainvoke）")


def hit_to_document(hit: RetrievalHit, result: RetrievalResult) -> Document:
    doc_id = f"{hit.collection}:{hit.source_id}:{hit.chunk_index}" if hit.chunk_index is not None else None
    return Document(
        id=doc_id,
        page_content=hit.content,
        metadata={
            "score": hit.score,
            "source": hit.source,
            "title": hit.title,
            "source_id": hit.source_id,
            "collection": hit.collection,
            "chunk_index": hit.chunk_index,
            "doc_key": hit.doc_key,
            "version": hit.version,
            "access_scope": hit.access_scope,
            "degraded": list(result.degraded),
        },
    )
