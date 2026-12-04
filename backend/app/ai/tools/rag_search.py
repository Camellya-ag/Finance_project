"""rag_search 工具：客服 Agent 访问知识库的唯一通道，只经 RAG 对外约定（app/ai/rag/contract.py）。

超时 3 秒：Embedding 1 秒 + Milvus 2 秒（架构 4.9），RAG 一侧超时后会自己转 MySQL 关键词检索并标记降级。
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from app.ai.rag.contract import AccessScope, CollectionName, RetrievalResult, get_retriever
from app.ai.tools.base import BaseTool, Degraded


class RagSearchTool(BaseTool):
    name = "rag_search"
    timeout_seconds = 3.0

    async def _execute(self, parameters: dict[str, Any]) -> RetrievalResult | Degraded:
        collection: CollectionName | None = parameters.get("collection")
        scopes: Collection[AccessScope] = parameters["access_scopes"]
        result = await get_retriever().retrieve(
            parameters["query"],
            collection=collection,
            top_k=parameters.get("top_k"),
            access_scopes=scopes,
        )
        if result.degraded:
            return Degraded(result, list(result.degraded))
        return result
