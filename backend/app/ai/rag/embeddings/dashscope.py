"""百炼 text-embedding-v3，走 OpenAI 兼容的 /embeddings 接口（架构 4.9，D-02）。"""

from __future__ import annotations

import logging

from openai import AsyncOpenAI

from app.ai.rag.embeddings.base import EmbeddingError
from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

# 入库是批量后台动作，超时比检索宽松；检索单条用 EMBEDDING_TIMEOUT_SECONDS
DOCUMENT_TIMEOUT_SECONDS = 30.0


class DashScopeEmbedder:
    def __init__(self, settings: Settings | None = None, client: AsyncOpenAI | None = None) -> None:
        self._s = settings or get_settings()
        self.model = self._s.EMBEDDING_MODEL
        self.dim = self._s.EMBEDDING_DIM
        self._client = client

    def _get_client(self) -> AsyncOpenAI:
        if self._client is None:
            key = self._s.DASHSCOPE_API_KEY.get_secret_value()
            if not key:
                raise EmbeddingError("DASHSCOPE_API_KEY 未配置，无法调用 Embedding")
            # max_retries=0：检索路径的 1 秒预算里不能再重试，失败直接降级
            self._client = AsyncOpenAI(api_key=key, base_url=self._s.DASHSCOPE_BASE_URL, max_retries=0)
        return self._client

    async def _embed(self, texts: list[str], timeout_s: float) -> list[list[float]]:
        client = self._get_client()
        try:
            resp = await client.embeddings.create(
                model=self.model,
                input=texts,
                dimensions=self.dim,
                encoding_format="float",
                timeout=timeout_s,
            )
        except Exception as exc:
            # 异常信息可能带请求内容，只记类型
            logger.warning("Embedding 调用失败: %s", type(exc).__name__)
            raise EmbeddingError(f"Embedding 调用失败: {type(exc).__name__}") from None
        items = sorted(resp.data, key=lambda d: d.index)
        vectors = [list(d.embedding) for d in items]
        if len(vectors) != len(texts) or any(len(v) != self.dim for v in vectors):
            raise EmbeddingError("Embedding 返回的条数或维度与预期不符")
        return vectors

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        batch = max(1, self._s.EMBEDDING_BATCH_SIZE)
        out: list[list[float]] = []
        for i in range(0, len(texts), batch):
            out.extend(await self._embed(texts[i : i + batch], DOCUMENT_TIMEOUT_SECONDS))
        return out

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([text], self._s.EMBEDDING_TIMEOUT_SECONDS))[0]
