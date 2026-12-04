"""RAG 组件的进程内单例：Embedder、向量库、Retriever。

应用启动时 build_default_retriever() 建好并 set_retriever()；知识服务也从这里取同一份。
都是惰性的：没配 DASHSCOPE_API_KEY、Milvus 没起来都不影响应用启动，用到时才失败（检索转降级）。
测试用 override_components() 换成假实现。
"""

from __future__ import annotations

from app.ai.rag.contract import set_retriever
from app.ai.rag.embeddings import DashScopeEmbedder, Embedder
from app.ai.rag.retrieval import MilvusVectorStore, RagRetriever, VectorStore

_embedder: Embedder | None = None
_store: VectorStore | None = None


def get_embedder() -> Embedder:
    global _embedder
    if _embedder is None:
        _embedder = DashScopeEmbedder()
    return _embedder


def get_vector_store() -> VectorStore:
    global _store
    if _store is None:
        _store = MilvusVectorStore()
    return _store


def override_components(embedder: Embedder | None, store: VectorStore | None) -> None:
    """测试用：换掉单例；传 None 恢复默认。"""
    global _embedder, _store
    _embedder, _store = embedder, store


def register_default_retriever() -> RagRetriever:
    retriever = RagRetriever(get_embedder(), get_vector_store())
    set_retriever(retriever)
    return retriever
