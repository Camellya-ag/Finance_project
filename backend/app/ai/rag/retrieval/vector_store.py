"""向量库接口。生产实现是 Milvus（milvus_store.py），测试可用内存版。"""

from __future__ import annotations

from collections.abc import Collection as _Collection
from dataclasses import dataclass
from typing import Any, Protocol

from app.ai.rag.contract import CollectionName


class VectorStoreError(Exception):
    """向量库不可用、超时或调用失败。检索侧据此转关键词降级。"""


@dataclass(frozen=True)
class VectorRow:
    """一块切片的入库行。"""

    content: str
    embedding: list[float]
    source_id: int
    access_scope: str
    metadata: dict[str, Any]


@dataclass(frozen=True)
class VectorHit:
    content: str
    score: float
    source_id: int
    access_scope: str
    metadata: dict[str, Any]


class VectorStore(Protocol):
    async def ensure_collections(self) -> None: ...

    async def insert(self, collection: CollectionName, rows: list[VectorRow]) -> int: ...

    async def search(
        self,
        collection: CollectionName,
        vector: list[float],
        *,
        limit: int,
        access_scopes: _Collection[str],
        timeout_s: float,
    ) -> list[VectorHit]: ...

    async def count_by_source(self, collection: CollectionName, source_id: int) -> int: ...

    async def delete_by_source(self, collection: CollectionName, source_id: int) -> int:
        """删除某个 source_id 的全部向量，返回删除条数。"""
        ...
