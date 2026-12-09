"""长期记忆镜像（FR-701，记忆架构设计三层记忆的长期层）。

记忆架构设计把长期层拆成三处：Milvus 存经验向量、Neo4j 存记忆关系、MinIO 存原始快照。
本模块在自动抽取写库成功后做一次 best-effort 镜像，三处各写一份，任何一处失败只记日志：

- Milvus：集合 `fin_memory_collection`，unit_id 作为 VARCHAR 主键，content + embedding +
  customer_id + tag + status + metadata；同 unit_id 重复写是 upsert，不会产生重复行。
- Neo4j：`(:Customer {customer_id})-[:HAS_MEMORY]->(:MemoryUnit {unit_id})`，节点属性带标签、
  内容、主客观分类、置信度和状态。
- MinIO：`memory/{customer_id}/{unit_id}.json`，保留单元原文，便于审计与恢复。

镜像不是对话主路径：失败不抛给调用方，不阻塞回复；开关 MEMORY_LONG_TERM_ENABLED 可整体关闭。
召回仍以 MySQL 画像 JSON + 场景重排为准（OQ-52），这里只解决"长期层是否真的落了三处存储"。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from pymilvus import DataType, MilvusClient

from app.ai.rag.embeddings.base import Embedder
from app.ai.tools.neo4j_tool import Neo4jClient
from app.core.config import Settings, get_settings
from app.core.storage.minio_storage import MinioStorage

logger = logging.getLogger(__name__)

_CONTENT_MAX = 8192
_MILVUS_TIMEOUT_SECONDS = 5.0


def _active_or_archived(units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [u for u in units if isinstance(u, dict) and u.get("id") and u.get("status") != "deleted"]


class MemoryMilvusMirror:
    """长期记忆向量镜像。只操作 settings.MEMORY_MILVUS_COLLECTION，不碰知识库三个正式集合。"""

    def __init__(self, settings: Settings | None = None, *, client: MilvusClient | None = None) -> None:
        self._s = settings or get_settings()
        self._client = client
        self._ready = False
        self._lock = asyncio.Lock()

    @property
    def collection(self) -> str:
        return self._s.MEMORY_MILVUS_COLLECTION

    @property
    def client(self) -> MilvusClient:
        if self._client is None:
            token = self._s.MILVUS_TOKEN.get_secret_value()
            self._client = MilvusClient(
                uri=self._s.MILVUS_URI, token=token or "", timeout=_MILVUS_TIMEOUT_SECONDS * 2
            )
        return self._client

    def _ensure_sync(self) -> None:
        client = self.client
        if client.has_collection(self.collection):
            client.load_collection(self.collection)
            return
        schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("unit_id", DataType.VARCHAR, max_length=64, is_primary=True)
        schema.add_field("content", DataType.VARCHAR, max_length=_CONTENT_MAX)
        schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=self._s.EMBEDDING_DIM)
        schema.add_field("customer_id", DataType.INT64)
        schema.add_field("tag", DataType.VARCHAR, max_length=64)
        schema.add_field("status", DataType.VARCHAR, max_length=16)
        schema.add_field("metadata", DataType.JSON)
        index = client.prepare_index_params()
        index.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")
        index.add_index(field_name="customer_id", index_type="INVERTED")
        client.create_collection(collection_name=self.collection, schema=schema, index_params=index)
        client.load_collection(self.collection)
        logger.info("已创建长期记忆 Milvus 集合 %s", self.collection)

    async def upsert(self, customer_id: int, units: list[dict[str, Any]], vectors: list[list[float]]) -> int:
        async with self._lock:
            if not self._ready:
                await asyncio.wait_for(asyncio.to_thread(self._ensure_sync), _MILVUS_TIMEOUT_SECONDS * 4)
                self._ready = True
        rows = []
        for unit, vector in zip(units, vectors, strict=True):
            rows.append(
                {
                    "unit_id": str(unit["id"]),
                    "content": str(unit.get("content") or "")[:_CONTENT_MAX],
                    "embedding": vector,
                    "customer_id": customer_id,
                    "tag": str(unit.get("tag") or "")[:64],
                    "status": str(unit.get("status") or "active")[:16],
                    "metadata": {
                        "info_type": unit.get("info_type"),
                        "confidence": unit.get("confidence"),
                        "evidence_count": unit.get("evidence_count"),
                        "source": unit.get("source"),
                        "update_time": unit.get("update_time"),
                    },
                }
            )
        await asyncio.wait_for(
            asyncio.to_thread(self.client.upsert, collection_name=self.collection, data=rows),
            _MILVUS_TIMEOUT_SECONDS,
        )
        return len(rows)


class MemoryNeo4jMirror:
    """长期记忆图谱镜像：客户与记忆单元的关系写进 Neo4j。"""

    _QUERY = """
    UNWIND $units AS u
    MERGE (c:Customer {customer_id: $customer_id})
    MERGE (m:MemoryUnit {unit_id: u.unit_id})
    SET m.tag = u.tag,
        m.content = u.content,
        m.info_type = u.info_type,
        m.confidence = u.confidence,
        m.evidence_count = u.evidence_count,
        m.status = u.status,
        m.update_time = u.update_time
    MERGE (c)-[:HAS_MEMORY]->(m)
    """

    def __init__(self, client: Neo4jClient | None = None) -> None:
        self._client = client

    @property
    def client(self) -> Neo4jClient:
        if self._client is None:
            self._client = Neo4jClient.from_settings()
        return self._client

    async def upsert(self, customer_id: int, units: list[dict[str, Any]]) -> int:
        rows = [
            {
                "unit_id": str(unit["id"]),
                "tag": unit.get("tag"),
                "content": str(unit.get("content") or "")[:2000],
                "info_type": unit.get("info_type"),
                "confidence": float(unit.get("confidence") or 0),
                "evidence_count": int(unit.get("evidence_count") or 0),
                "status": unit.get("status") or "active",
                "update_time": unit.get("update_time"),
            }
            for unit in units
        ]
        await self.client.write_batch([(self._QUERY, {"customer_id": customer_id, "units": rows})])
        return len(rows)


class MemoryMinioMirror:
    """长期记忆原始快照：每个单元一份 JSON，放 MinIO。"""

    def __init__(self, storage: MinioStorage | None = None) -> None:
        self._storage = storage

    @property
    def storage(self) -> MinioStorage:
        if self._storage is None:
            self._storage = MinioStorage.from_settings()
        return self._storage

    async def upsert(self, customer_id: int, units: list[dict[str, Any]]) -> int:
        prefix = get_settings().MEMORY_MINIO_PREFIX.strip("/") or "memory"
        for unit in units:
            payload = json.dumps(unit, ensure_ascii=False, default=str).encode()
            await self.storage.upload(
                data=payload,
                object_key=f"{prefix}/{customer_id}/{unit['id']}.json",
                content_type="application/json",
            )
        return len(units)


async def mirror_memory_units(
    customer_id: int,
    units: list[dict[str, Any]],
    *,
    embedder: Embedder | None = None,
    milvus: MemoryMilvusMirror | None = None,
    neo4j: MemoryNeo4jMirror | None = None,
    minio: MemoryMinioMirror | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """把记忆单元镜像到 Milvus / Neo4j / MinIO。返回各存储写入条数与失败原因，不抛异常。"""
    s = settings or get_settings()
    if not s.MEMORY_LONG_TERM_ENABLED:
        return {"enabled": False}
    selected = _active_or_archived(units)
    if not selected:
        return {"enabled": True, "units": 0, "milvus": 0, "neo4j": 0, "minio": 0}

    result: dict[str, Any] = {"enabled": True, "units": len(selected)}
    try:
        if embedder is None:
            from app.ai.rag.factory import get_embedder

            embedder = get_embedder()
        vectors = await embedder.embed_documents([str(u.get("content") or "") for u in selected])
        result["milvus"] = await (milvus or MemoryMilvusMirror(s)).upsert(customer_id, selected, vectors)
    except Exception as exc:  # noqa: BLE001 - 长期镜像失败只降级，不影响主流程
        result["milvus_error"] = type(exc).__name__
        logger.warning("长期记忆 Milvus 镜像失败: %s", type(exc).__name__)
    try:
        result["neo4j"] = await (neo4j or MemoryNeo4jMirror()).upsert(customer_id, selected)
    except Exception as exc:  # noqa: BLE001
        result["neo4j_error"] = type(exc).__name__
        logger.warning("长期记忆 Neo4j 镜像失败: %s", type(exc).__name__)
    try:
        result["minio"] = await (minio or MemoryMinioMirror()).upsert(customer_id, selected)
    except Exception as exc:  # noqa: BLE001
        result["minio_error"] = type(exc).__name__
        logger.warning("长期记忆 MinIO 镜像失败: %s", type(exc).__name__)
    return result
