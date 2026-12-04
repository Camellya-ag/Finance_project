"""Milvus 向量库实现（pymilvus 2.5 MilvusClient，表设计第七节）。

- 集合不存在就建，字段与索引参数按表设计第七节；存在就只确认已加载，不改它。
- 只操作本项目的 3 个集合（name_prefix + 表设计里的集合名），不碰 Milvus 里的其他集合。
  name_prefix 给测试用：测试建 `<前缀>fin_faq_collection`，用完 drop，不碰正式集合。
- MilvusClient 是同步的，全部调用放到线程里，并用 asyncio.wait_for 兜底，超时即抛 VectorStoreError。
- 搜索和 count 用 Strong 一致性：上传后立刻能检索到，删除后立刻检索不到。
- 删除前先 count，返回的删除条数以它为准。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection as _Collection
from typing import Any

from pymilvus import DataType, MilvusClient

from app.ai.rag.contract import COLLECTION_TABLE, CollectionName
from app.ai.rag.retrieval.config import ALL_COLLECTIONS, SPECS
from app.ai.rag.retrieval.vector_store import VectorHit, VectorRow, VectorStoreError
from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_VALID_SCOPES = {"公开", "内部"}
_CONTENT_MAX = 8192


class MilvusVectorStore:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: MilvusClient | None = None,
        name_prefix: str = "",
    ) -> None:
        self._s = settings or get_settings()
        self._client = client
        self._prefix = name_prefix
        self._ready = False
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ 基础
    def collection_name(self, collection: CollectionName) -> str:
        return self._prefix + COLLECTION_TABLE[collection]

    @property
    def client(self) -> MilvusClient:
        if self._client is None:
            token = self._s.MILVUS_TOKEN.get_secret_value()
            self._client = MilvusClient(
                uri=self._s.MILVUS_URI, token=token or "", timeout=self._s.MILVUS_TIMEOUT_SECONDS * 3
            )
        return self._client

    async def _run(self, target, *, deadline: float | None = None, **kwargs):
        """在线程里调用。target 是 MilvusClient 的方法名，或一个无参的同步函数。

        客户端也在线程里惰性创建，Milvus 连不上时不会卡住事件循环。
        """
        try:
            if isinstance(target, str):
                coro = asyncio.to_thread(lambda: getattr(self.client, target)(**kwargs))
            else:
                coro = asyncio.to_thread(target)
            return await (asyncio.wait_for(coro, deadline) if deadline else coro)
        except TimeoutError:
            raise VectorStoreError("Milvus 调用超时") from None
        except VectorStoreError:
            raise
        except Exception as exc:
            logger.warning("Milvus 调用失败: %s", type(exc).__name__)
            raise VectorStoreError(f"Milvus 调用失败: {type(exc).__name__}") from None

    # ------------------------------------------------------------ 建集合
    def _create_schema_and_index(self, collection: CollectionName):
        spec = SPECS[collection]
        client = self.client
        schema = client.create_schema(auto_id=True, enable_dynamic_field=False)
        schema.add_field("id", DataType.INT64, is_primary=True, auto_id=True)
        schema.add_field("content", DataType.VARCHAR, max_length=_CONTENT_MAX)
        schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=self._s.EMBEDDING_DIM)
        schema.add_field("source_id", DataType.INT64)
        schema.add_field("access_scope", DataType.VARCHAR, max_length=8)
        schema.add_field("metadata", DataType.JSON)
        index = client.prepare_index_params()
        index.add_index(
            field_name="embedding", index_type=spec.index_type, metric_type="COSINE", params=dict(spec.index_params)
        )
        index.add_index(field_name="source_id", index_type="INVERTED")
        return schema, index

    def _ensure_sync(self) -> None:
        client = self.client
        for coll in ALL_COLLECTIONS:
            name = self.collection_name(coll)
            if client.has_collection(name):
                client.load_collection(name)
                continue
            schema, index = self._create_schema_and_index(coll)
            client.create_collection(collection_name=name, schema=schema, index_params=index)
            logger.info("已创建 Milvus 集合 %s", name)

    async def ensure_collections(self) -> None:
        async with self._lock:
            if self._ready:
                return
            await self._run(self._ensure_sync, deadline=self._s.MILVUS_TIMEOUT_SECONDS * 15)
            self._ready = True

    def _drop_sync(self) -> None:
        for coll in ALL_COLLECTIONS:
            name = self.collection_name(coll)
            if self.client.has_collection(name):
                self.client.drop_collection(name)

    async def drop_collections(self) -> None:
        """只给测试用：删掉 name_prefix 下的 3 个集合。没有前缀时拒绝，避免误删正式集合。"""
        if not self._prefix:
            raise VectorStoreError("没有 name_prefix 时不允许删除集合")
        await self._run(self._drop_sync)
        self._ready = False

    # ------------------------------------------------------------ 读写
    async def insert(self, collection: CollectionName, rows: list[VectorRow]) -> int:
        if not rows:
            return 0
        data = []
        for r in rows:
            if r.access_scope not in _VALID_SCOPES:
                raise VectorStoreError("access_scope 取值不合法")
            data.append(
                {
                    "content": r.content,
                    "embedding": r.embedding,
                    "source_id": r.source_id,
                    "access_scope": r.access_scope,
                    "metadata": r.metadata,
                }
            )
        name = self.collection_name(collection)
        total = 0
        for i in range(0, len(data), 200):
            batch = data[i : i + 200]
            res = await self._run("insert", collection_name=name, data=batch)
            total += int(res.get("insert_count", len(batch)))
        return total

    async def search(
        self,
        collection: CollectionName,
        vector: list[float],
        *,
        limit: int,
        access_scopes: _Collection[str],
        timeout_s: float,
    ) -> list[VectorHit]:
        scopes = sorted(s for s in access_scopes if s in _VALID_SCOPES)
        if not scopes:
            return []
        scope_expr = ", ".join(f'"{s}"' for s in scopes)  # 取值已限定在白名单内，不拼用户输入
        spec = SPECS[collection]
        res = await self._run(
            "search",
            collection_name=self.collection_name(collection),
            data=[vector],
            anns_field="embedding",
            limit=limit,
            filter=f"access_scope in [{scope_expr}]",
            output_fields=["content", "source_id", "access_scope", "metadata"],
            search_params={"metric_type": "COSINE", "params": dict(spec.search_params)},
            timeout=timeout_s,
            consistency_level="Strong",
        )
        hits: list[VectorHit] = []
        for item in res[0] if res else []:
            entity: dict[str, Any] = item.get("entity", {})
            hits.append(
                VectorHit(
                    content=entity.get("content", ""),
                    score=float(item["distance"]),
                    source_id=int(entity.get("source_id", 0)),
                    access_scope=entity.get("access_scope", ""),
                    metadata=entity.get("metadata") or {},
                )
            )
        return hits

    async def count_by_source(self, collection: CollectionName, source_id: int) -> int:
        res = await self._run(
            "query",
            collection_name=self.collection_name(collection),
            filter=f"source_id == {int(source_id)}",
            output_fields=["count(*)"],
            consistency_level="Strong",
        )
        return int(res[0]["count(*)"]) if res else 0

    async def delete_by_source(self, collection: CollectionName, source_id: int) -> int:
        before = await self.count_by_source(collection, source_id)
        if before:
            await self._run(
                "delete",
                collection_name=self.collection_name(collection),
                filter=f"source_id == {int(source_id)}",
            )
        return before
