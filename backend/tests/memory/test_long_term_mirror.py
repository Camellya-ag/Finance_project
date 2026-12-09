"""长期记忆三处镜像（FR-701）：Milvus / Neo4j / MinIO 各写一份，失败互不影响。"""

from __future__ import annotations

from typing import Any

import pytest

from app.core.config import Settings
from app.service.memory_long_term import MemoryMinioMirror, MemoryNeo4jMirror, mirror_memory_units


class FakeEmbedder:
    model = "fake"
    dim = 3

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.texts = list(texts)
        return [[0.1, 0.2, 0.3] for _ in texts]

    async def embed_query(self, text: str) -> list[float]:  # pragma: no cover - 镜像不用
        return [0.1, 0.2, 0.3]


class FakeMilvus:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[int, list[dict[str, Any]], list[list[float]]]] = []

    async def upsert(self, customer_id: int, units: list[dict[str, Any]], vectors: list[list[float]]) -> int:
        if self.fail:
            raise RuntimeError("milvus down")
        self.calls.append((customer_id, units, vectors))
        return len(units)


class FakeNeo4jClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def write_batch(self, statements: list[tuple[str, dict[str, Any]]]) -> None:
        if self.fail:
            raise RuntimeError("neo4j down")
        self.calls.extend(statements)


class FakeStorage:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.objects: dict[str, bytes] = {}

    async def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        if self.fail:
            raise RuntimeError("minio down")
        assert content_type == "application/json"
        self.objects[object_key] = data
        return f"wealth-docs/{object_key}"


class FailingMirror:
    async def upsert(self, *args: Any, **kwargs: Any) -> int:
        raise RuntimeError("down")


UNITS = [
    {
        "id": "u1",
        "tag": "product_preference",
        "content": "债券基金",
        "info_type": "主观观点",
        "source": "AI对话提取",
        "confidence": 0.6,
        "evidence_count": 2,
        "status": "active",
        "update_time": "2026-12-09T10:00:00+08:00",
    },
    {
        "id": "u2",
        "tag": "annual_income",
        "content": "50万",
        "info_type": "客观事实",
        "source": "风评问卷",
        "confidence": 0.9,
        "evidence_count": 1,
        "status": "archived",
        "update_time": "2026-12-09T10:00:00+08:00",
    },
    {"id": "u3", "tag": "deleted", "content": "已删除", "status": "deleted"},
]


async def test_mirror_writes_three_stores_and_skips_deleted():
    milvus, neo4j_client, storage = FakeMilvus(), FakeNeo4jClient(), FakeStorage()
    result = await mirror_memory_units(
        77445,
        UNITS,
        embedder=FakeEmbedder(),
        milvus=milvus,
        neo4j=MemoryNeo4jMirror(neo4j_client),
        minio=MemoryMinioMirror(storage),
    )

    assert result == {"enabled": True, "units": 2, "milvus": 2, "neo4j": 2, "minio": 2}
    assert milvus.calls[0][0] == 77445
    assert [u["id"] for u in milvus.calls[0][1]] == ["u1", "u2"]  # deleted 不镜像
    assert set(storage.objects) == {"memory/77445/u1.json", "memory/77445/u2.json"}
    query, params = neo4j_client.calls[0]
    assert "HAS_MEMORY" in query
    assert params["customer_id"] == 77445
    assert [u["unit_id"] for u in params["units"]] == ["u1", "u2"]


async def test_mirror_failure_is_isolated_per_store():
    result = await mirror_memory_units(
        77445,
        UNITS,
        embedder=FakeEmbedder(),
        milvus=FailingMirror(),
        neo4j=MemoryNeo4jMirror(FakeNeo4jClient(fail=True)),
        minio=MemoryMinioMirror(FakeStorage()),
    )

    assert result["milvus_error"] == "RuntimeError"
    assert result["neo4j_error"] == "RuntimeError"
    assert result["minio"] == 2  # 前两处失败不影响 MinIO


async def test_mirror_can_be_disabled():
    result = await mirror_memory_units(
        77445,
        UNITS,
        embedder=FakeEmbedder(),
        milvus=FakeMilvus(),
        neo4j=MemoryNeo4jMirror(FakeNeo4jClient()),
        minio=MemoryMinioMirror(FakeStorage()),
        settings=Settings(MEMORY_LONG_TERM_ENABLED=False),
    )
    assert result == {"enabled": False}
