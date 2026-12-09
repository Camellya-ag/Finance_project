"""RAG 检索的对外接口（D2 定义，RAG 与客服 Agent 两边按此对接）。

客服 Agent 只依赖本文件的类型和 Retriever 协议，不直接调用 Milvus、Embedding 或 MySQL。
RAG 一侧在 app/ai/rag/ 下实现 Retriever，并通过 set_retriever() 注册实例。

约定（架构 4.9、表设计第七节、API 2.4）：
- collection 取 "faq" / "product" / "policy"，对应 fin_faq_collection 等 3 个集合；None 表示三个都查、合并排序。
- top_k、min_score 为 None 时用集合默认值：FAQ TopK 3、阈值 0.75；产品、政策 TopK 5、阈值 0.65
  （2026-12-04 按真实 Embedding 分数从 0.7 下调，OQ-10）。
- access_scopes 是允许召回的访问范围。客户角色只传 {"公开"}；员工传 {"公开", "内部"}（FR-108）。
- 查询文本送 Embedding 前由 Retriever 自己做占位符脱敏（core/mask.PlaceholderMasker），调用方不用管。
- 结果里只有分数不低于阈值的命中；全部低于阈值时 hits 为空、below_threshold 为 True，调用方返回兜底话术（FR-105）。
- Milvus 超过 2 秒或 Embedding 失败时，转 MySQL fin_knowledge_meta.content 关键词检索，degraded 记录原因
  （"milvus" 或 "embedding"），命中的 score 为 None。
- 只召回 fin_knowledge_meta.status = '有效' 的文档版本。
"""

from __future__ import annotations

from collections.abc import Collection as _Collection
from dataclasses import dataclass, field
from typing import Literal, Protocol

CollectionName = Literal["faq", "product", "policy"]
AccessScope = Literal["公开", "内部"]

COLLECTION_TABLE: dict[CollectionName, str] = {
    "faq": "fin_faq_collection",
    "product": "fin_product_collection",
    "policy": "fin_policy_collection",
}

PUBLIC_ONLY: frozenset[AccessScope] = frozenset({"公开"})
ALL_SCOPES: frozenset[AccessScope] = frozenset({"公开", "内部"})


@dataclass(frozen=True)
class RetrievalHit:
    content: str  # 切片正文（降级时为命中位置前后约 200 字的片段）
    score: float | None  # 余弦相似度；关键词降级时为 None
    source: str  # 来源文件名，如 高频问答对.txt
    source_id: int  # fin_knowledge_meta.id
    title: str  # 文档标题或切片的标题路径
    collection: CollectionName
    chunk_index: int | None = None
    rerank_score: float | None = None  # 重排相关度，不改变余弦相似度的含义
    # 来源元数据（FR-105 来源可回查）：直接取自 fin_knowledge_meta，降级检索同样带出。
    doc_key: str = ""
    version: str = ""
    access_scope: str = "公开"


@dataclass(frozen=True)
class RetrievalResult:
    hits: list[RetrievalHit] = field(default_factory=list)
    below_threshold: bool = False  # 有候选但都低于阈值，或一个候选都没有
    degraded: list[str] = field(default_factory=list)  # "milvus" / "embedding"
    elapsed_ms: int = 0


class Retriever(Protocol):
    async def retrieve(
        self,
        query: str,
        *,
        collection: CollectionName | None = None,
        top_k: int | None = None,
        min_score: float | None = None,
        access_scopes: _Collection[AccessScope] = PUBLIC_ONLY,
    ) -> RetrievalResult: ...


_retriever: Retriever | None = None


def set_retriever(retriever: Retriever | None) -> None:
    """RAG 一侧在应用启动时注册实现；测试里可以注册一个假的实现。"""
    global _retriever
    _retriever = retriever


def get_retriever() -> Retriever:
    if _retriever is None:
        raise RuntimeError("RAG Retriever 未注册：app/ai/rag 需在启动时调用 set_retriever()")
    return _retriever
