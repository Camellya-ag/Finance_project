"""百炼文本重排；调用方负责先脱敏问题并仅提供知识库片段。"""

from __future__ import annotations

import asyncio
import math
from typing import Protocol

import httpx

from app.ai.rag.retrieval.config import RERANK_TIMEOUT_SECONDS
from app.core.config import Settings, get_settings

RERANK_URL = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"


class RerankError(Exception):
    """重排不可用，调用方可转用原召回排序。"""


class Reranker(Protocol):
    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        """按输入文档顺序返回相关度；问题必须已经脱敏。"""
        ...


class DashScopeReranker:
    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = RERANK_TIMEOUT_SECONDS,
    ) -> None:
        self._s = settings or get_settings()
        self._client = client
        self._owns_client = client is None
        self._timeout_s = timeout_s

    async def aclose(self) -> None:
        """关闭自身创建的连接池；注入的客户端由调用方管理。"""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        key = self._s.DASHSCOPE_API_KEY.get_secret_value()
        if not key:
            raise RerankError("DASHSCOPE_API_KEY 未配置，无法调用重排")
        headers = {"Authorization": f"Bearer {key}"}
        body = {
            "model": self._s.RERANK_MODEL,
            "input": {"query": query, "documents": documents},
            "parameters": {"top_n": len(documents), "return_documents": False},
        }
        try:
            async with asyncio.timeout(self._timeout_s):
                if self._client is None:
                    self._client = httpx.AsyncClient(timeout=self._timeout_s)
                response = await self._client.post(RERANK_URL, headers=headers, json=body, timeout=self._timeout_s)
                response.raise_for_status()
                results = response.json()["output"]["results"]
                scores: list[float | None] = [None] * len(documents)
                for item in results:
                    index = item["index"]
                    value = item["relevance_score"]
                    if (
                        type(index) is not int
                        or not 0 <= index < len(scores)
                        or scores[index] is not None
                        or isinstance(value, bool)
                        or not isinstance(value, (int, float))
                        or not math.isfinite(value)
                    ):
                        raise ValueError("重排结果无效")
                    scores[index] = float(value)
                if any(score is None for score in scores):
                    raise ValueError("重排结果不完整")
                return [score for score in scores if score is not None]
        except Exception as exc:
            # 不输出异常内容：上游可能在错误里附带请求正文或密钥。
            raise RerankError(f"重排调用失败：{type(exc).__name__}") from None
