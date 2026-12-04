"""MinIO 适配器（拷自基项目 minio_storage.py 后修改，架构二、D-03）。

与基项目的差异：
- 去掉匿名读：不再 set_bucket_policy，桶保持私有。知识原文只经后端读取。
- upload 返回 "bucket/object_key"，不返回公开地址。
- 新增 move_to_archive：删除文档时把对象移到同一桶的 archive/ 前缀下（FR-103）。
- 配置来自 settings（MINIO_ENDPOINT、MINIO_ACCESS_KEY、MINIO_SECRET_KEY、MINIO_BUCKET、MINIO_SECURE），
  没有内置默认账号。
- minio SDK 是同步的，所有网络调用用 asyncio.to_thread 包一层（架构 3.2）。
"""

from __future__ import annotations

import asyncio
import logging
from io import BytesIO

from minio import Minio
from minio.commonconfig import CopySource

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.storage.base import StorageStrategy
from app.core.storage.naming import archive_key

logger = logging.getLogger(__name__)


class StorageError(AppError):
    http_status = 500
    code = 500
    default_message = "文件存储失败"


def _endpoint_and_secure(raw: str, secure_flag: bool) -> tuple[str, bool]:
    """地址收成 host:port。写了 https:// 强制 TLS，写了 http:// 强制明文，否则看 MINIO_SECURE。"""
    value = raw.strip().rstrip("/")
    if value.startswith("https://"):
        return value[len("https://") :], True
    if value.startswith("http://"):
        return value[len("http://") :], False
    return value, secure_flag


class MinioStorage(StorageStrategy):
    name = "minio"

    def __init__(self, client: Minio, bucket: str) -> None:
        self._client = client
        self._bucket = bucket
        self._bucket_ready = False

    @property
    def bucket(self) -> str:
        return self._bucket

    @classmethod
    def from_settings(cls) -> MinioStorage:
        s = get_settings()
        access = s.MINIO_ACCESS_KEY.get_secret_value()
        secret = s.MINIO_SECRET_KEY.get_secret_value()
        if not (s.MINIO_ENDPOINT and access and secret and s.MINIO_BUCKET):
            raise StorageError("MinIO 未配置（MINIO_ENDPOINT / MINIO_ACCESS_KEY / MINIO_SECRET_KEY / MINIO_BUCKET）")
        endpoint, secure = _endpoint_and_secure(s.MINIO_ENDPOINT, s.MINIO_SECURE)
        return cls(Minio(endpoint, access_key=access, secret_key=secret, secure=secure), s.MINIO_BUCKET)

    def _path(self, key: str) -> str:
        return f"{self._bucket}/{key}"

    def _ensure_bucket(self) -> None:
        """桶不存在就建（私有，不设任何策略）。"""
        if self._bucket_ready:
            return
        if not self._client.bucket_exists(self._bucket):
            self._client.make_bucket(self._bucket)
        self._bucket_ready = True

    async def ping(self) -> None:
        """健康检查：能认证并查询目标桶即视为可用（桶不存在也算可用，首次上传时创建）。"""
        await asyncio.to_thread(self._client.bucket_exists, self._bucket)

    async def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        def _put() -> None:
            self._ensure_bucket()
            self._client.put_object(
                self._bucket, object_key, BytesIO(data), length=len(data), content_type=content_type
            )

        try:
            await asyncio.to_thread(_put)
        except Exception:
            logger.exception("MinIO 上传失败 bucket=%s key=%s", self._bucket, object_key)
            raise StorageError("文件上传失败") from None
        return self._path(object_key)

    async def get_bytes(self, object_key: str) -> bytes:
        def _get() -> bytes:
            resp = self._client.get_object(self._bucket, object_key)
            try:
                return resp.read()
            finally:
                resp.close()
                resp.release_conn()

        try:
            return await asyncio.to_thread(_get)
        except Exception:
            logger.exception("MinIO 读取失败 bucket=%s key=%s", self._bucket, object_key)
            raise StorageError("文件读取失败") from None

    async def move_to_archive(self, object_key: str) -> str:
        """服务端复制到 archive/ 前缀，再删除原对象。复制成功、删除失败时原对象保留，返回归档路径并记错误日志。"""
        target = archive_key(object_key)
        if target == object_key:
            return self._path(target)

        def _copy() -> None:
            self._client.copy_object(self._bucket, target, CopySource(self._bucket, object_key))

        try:
            await asyncio.to_thread(_copy)
        except Exception:
            logger.exception("MinIO 归档复制失败 bucket=%s key=%s", self._bucket, object_key)
            raise StorageError("文件归档失败") from None
        try:
            await asyncio.to_thread(self._client.remove_object, self._bucket, object_key)
        except Exception:
            logger.exception("MinIO 归档后删除原对象失败 bucket=%s key=%s", self._bucket, object_key)
        return self._path(target)
