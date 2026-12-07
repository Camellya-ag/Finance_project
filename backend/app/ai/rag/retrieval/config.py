"""3 个集合的检索默认值与索引参数（表设计第七节，需求 §3.4、OQ-10）。"""

from __future__ import annotations

from dataclasses import dataclass

from app.ai.rag.contract import COLLECTION_TABLE, CollectionName

ALL_COLLECTIONS: tuple[CollectionName, ...] = ("faq", "product", "policy")
TABLE_TO_COLLECTION: dict[str, CollectionName] = {v: k for k, v in COLLECTION_TABLE.items()}

# fin_knowledge_meta.knowledge_type → 集合。操作指南（公司新人指南，内部资料）放政策集合（表设计第七节）。
# 市场研报在文档里没有指定集合，暂放产品集合。
TYPE_TO_COLLECTION: dict[str, CollectionName] = {
    "FAQ": "faq",
    "产品说明": "product",
    "市场研报": "product",
    "政策法规": "policy",
    "操作指南": "policy",
}


@dataclass(frozen=True)
class CollectionSpec:
    name: CollectionName
    top_k: int
    min_score: float
    index_type: str
    index_params: dict
    search_params: dict


SPECS: dict[CollectionName, CollectionSpec] = {
    "faq": CollectionSpec("faq", 3, 0.75, "HNSW", {"M": 16, "efConstruction": 200}, {"ef": 64}),
    "product": CollectionSpec("product", 5, 0.65, "IVF_FLAT", {"nlist": 32}, {"nprobe": 8}),
    "policy": CollectionSpec("policy", 5, 0.65, "IVF_FLAT", {"nlist": 32}, {"nprobe": 8}),
}

# 不指定集合、也没有 top_k 时，合并结果最多返回的条数（产品、政策的默认 TopK）
MERGED_DEFAULT_TOP_K = 5

# 混合检索与重排参数（OQ-43）；阈值是暂定值，接入后须用真实评测校准。
HYBRID_ENABLED = True
# 本机网络下 13 题中 12 题重排超过 1 秒，默认关闭（2026-12-07 开发者定）。
RERANK_ENABLED = False
VECTOR_CANDIDATES_PER_COLLECTION = 20
KEYWORD_CANDIDATES = 20
RRF_K = 60
RERANK_MAX_CANDIDATES = 20
RERANK_TIMEOUT_SECONDS = 1.0
RERANK_SCORE_THRESHOLD = 0.5
