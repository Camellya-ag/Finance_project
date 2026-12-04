"""Embedding 抽象：生产用百炼，测试注入确定性的假实现。"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class EmbeddingError(Exception):
    """Embedding 调用失败（未配置 Key、超时、接口报错、返回维度不对）。检索侧据此转关键词降级。"""


@runtime_checkable
class Embedder(Protocol):
    model: str
    dim: int

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """入库用：按批调用，返回与 texts 等长的向量列表。"""
        ...

    async def embed_query(self, text: str) -> list[float]:
        """检索用：单条，超时按 EMBEDDING_TIMEOUT_SECONDS。调用方负责先脱敏。"""
        ...
