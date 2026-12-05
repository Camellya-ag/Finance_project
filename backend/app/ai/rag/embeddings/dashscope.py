"""百炼 text-embedding-v3，用 LangChain 的 OpenAIEmbeddings 接 OpenAI 兼容接口（OQ-39，架构 4.9，D-02）。

Embedding 组件按 OQ-39 迁移为 langchain-openai；本类只做适配：
- 缺 Key 时报 EmbeddingError 而不是让 OpenAIEmbeddings 抛别的异常；
- 入库与检索各自传 timeout（LangChain 的 timeout 只能按调用传，不能按实例）；
- 复核返回条数与维度，不符转 EmbeddingError；
- max_retries=0：检索路径的 1 秒预算里不能再重试，失败直接降级。
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_openai import OpenAIEmbeddings

from app.ai.rag.embeddings.base import EmbeddingError
from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

# 入库是批量后台动作，超时比检索宽松；检索单条用 EMBEDDING_TIMEOUT_SECONDS
DOCUMENT_TIMEOUT_SECONDS = 30.0


class DashScopeEmbedder:
    def __init__(self, settings: Settings | None = None, client: Any | None = None) -> None:
        """client 是测试注入的 openai.AsyncOpenAI 或其 .embeddings，用于 httpx MockTransport。"""
        self._s = settings or get_settings()
        self.model = self._s.EMBEDDING_MODEL
        self.dim = self._s.EMBEDDING_DIM
        self._injected_client = client
        self._embeddings: OpenAIEmbeddings | None = None

    def _get_embeddings(self) -> OpenAIEmbeddings:
        if self._embeddings is None:
            key = self._s.DASHSCOPE_API_KEY.get_secret_value()
            if not key and self._injected_client is None:
                raise EmbeddingError("DASHSCOPE_API_KEY 未配置，无法调用 Embedding")
            kwargs: dict = {
                "model": self.model,
                "dimensions": self.dim,
                "openai_api_key": key or "sk-unused",  # 注入客户端时用不到，填占位跳过校验
                "openai_api_base": self._s.DASHSCOPE_BASE_URL,
                "max_retries": 0,
                "chunk_size": max(1, self._s.EMBEDDING_BATCH_SIZE),
                # 不做 tiktoken 长度预估：中文估算不准，超长由服务端报错转降级
                "check_embedding_ctx_length": False,
            }
            if self._injected_client is not None:
                # OpenAIEmbeddings 的 async_client 是 .embeddings 资源对象，不是整个 AsyncOpenAI
                injected = getattr(self._injected_client, "embeddings", self._injected_client)
                kwargs["async_client"] = injected
            self._embeddings = OpenAIEmbeddings(**kwargs)
        return self._embeddings

    async def _embed(self, texts: list[str], timeout_s: float) -> list[list[float]]:
        embeddings = self._get_embeddings()
        try:
            vectors = await embeddings.aembed_documents(texts, timeout=timeout_s)
        except Exception as exc:
            # 异常信息可能带请求内容，只记类型
            logger.warning("Embedding 调用失败: %s", type(exc).__name__)
            raise EmbeddingError(f"Embedding 调用失败: {type(exc).__name__}") from None
        vectors = [list(v) for v in vectors]
        if len(vectors) != len(texts) or any(len(v) != self.dim for v in vectors):
            raise EmbeddingError("Embedding 返回的条数或维度与预期不符")
        return vectors

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """入库用：分批调用（批大小在 OpenAIEmbeddings 的 chunk_size）。"""
        return await self._embed(texts, DOCUMENT_TIMEOUT_SECONDS)

    async def embed_query(self, text: str) -> list[float]:
        """检索用：单条，超时按 EMBEDDING_TIMEOUT_SECONDS。调用方负责先脱敏。"""
        return (await self._embed([text], self._s.EMBEDDING_TIMEOUT_SECONDS))[0]
