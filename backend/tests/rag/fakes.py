"""RAG 测试用的假实现：确定性 Embedder、内存向量库、内存对象存储。"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from collections.abc import Collection

from app.ai.rag.contract import CollectionName
from app.ai.rag.embeddings.base import EmbeddingError
from app.ai.rag.retrieval.vector_store import VectorHit, VectorRow, VectorStoreError
from app.core.storage.base import StorageStrategy
from app.core.storage.naming import archive_key

DIM = 1024
_TOKEN = re.compile(r"[A-Za-z0-9]+|[一-鿿]")


def _tokens(text: str) -> list[str]:
    chars = _TOKEN.findall(text.lower())
    # 单字加相邻二元组：词面重合越多，余弦越高
    return chars + [a + b for a, b in zip(chars, chars[1:], strict=False)]


def hash_vector(text: str) -> list[float]:
    vec = [0.0] * DIM
    for tok in _tokens(text):
        h = int.from_bytes(hashlib.md5(tok.encode()).digest()[:4], "big")  # noqa: S324
        vec[h % DIM] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class HashEmbedder:
    """词面哈希向量：相同文本得到相同向量（余弦 1.0），不相关文本接近 0。"""

    model = "fake-embedding"
    dim = DIM

    def __init__(self) -> None:
        self.fail = False
        self.delay = 0.0
        self.query_calls: list[str] = []
        self.doc_calls = 0

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.doc_calls += 1
        if self.fail:
            raise EmbeddingError("fake embedding down")
        return [hash_vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.query_calls.append(text)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise EmbeddingError("fake embedding down")
        return hash_vector(text)


class MemoryVectorStore:
    """向量库内存版，行为对齐 MilvusVectorStore：余弦、按 access_scope 过滤、按 source_id 删除。"""

    def __init__(self) -> None:
        self.rows: dict[str, list[VectorRow]] = {"faq": [], "product": [], "policy": []}
        self.fail = False
        self.delay = 0.0

    async def ensure_collections(self) -> None:
        return None

    async def insert(self, collection: CollectionName, rows: list[VectorRow]) -> int:
        if self.fail:
            raise VectorStoreError("fake milvus down")
        self.rows[collection].extend(rows)
        return len(rows)

    async def search(
        self,
        collection: CollectionName,
        vector: list[float],
        *,
        limit: int,
        access_scopes: Collection[str],
        timeout_s: float,
    ) -> list[VectorHit]:
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise VectorStoreError("fake milvus down")
        scored = [
            VectorHit(
                r.content,
                sum(a * b for a, b in zip(vector, r.embedding, strict=True)),
                r.source_id,
                r.access_scope,
                r.metadata,
            )
            for r in self.rows[collection]
            if r.access_scope in access_scopes
        ]
        scored.sort(key=lambda h: -h.score)
        return scored[:limit]

    async def count_by_source(self, collection: CollectionName, source_id: int) -> int:
        return sum(1 for r in self.rows[collection] if r.source_id == source_id)

    async def delete_by_source(self, collection: CollectionName, source_id: int) -> int:
        before = len(self.rows[collection])
        self.rows[collection] = [r for r in self.rows[collection] if r.source_id != source_id]
        return before - len(self.rows[collection])


class MemoryStorage(StorageStrategy):
    name = "memory"
    bucket = "wealth-docs"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.archived: list[str] = []

    async def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        self.objects[object_key] = data
        return f"{self.bucket}/{object_key}"

    async def move_to_archive(self, object_key: str) -> str:
        target = archive_key(object_key)
        if object_key in self.objects:
            self.objects[target] = self.objects.pop(object_key)
        self.archived.append(object_key)
        return f"{self.bucket}/{target}"
