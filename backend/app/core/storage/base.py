"""存储策略接口（拷自基项目 storage/base.py 后修改）。本项目只有 MinIO 一种实现。"""

from __future__ import annotations

from abc import ABC, abstractmethod


class StorageStrategy(ABC):
    """把字节存进私有桶，返回对象路径（bucket/object_key），不返回公开地址。"""

    name: str

    @abstractmethod
    async def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        """保存文件，返回 "bucket/object_key"（写入 fin_knowledge_meta.minio_path）。"""

    @abstractmethod
    async def move_to_archive(self, object_key: str) -> str:
        """把对象移到同一桶的 archive/ 前缀下（FR-103 删除文档），返回新的 "bucket/object_key"。"""
