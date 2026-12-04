# 导入用途说明
# json：桶策略交给 MinIO 时必须是 JSON 字符串。
# logging：上传失败时记异常栈。响应文案固定，不包含账号和内部报错。
# os：读取地址、账号、桶名和是否走 TLS。没配时用本机 Docker 的默认值。
# io.BytesIO：put_object 要的是可读流，不能直接给 bytes。
# minio.Minio：访问 9002 上的 S3 接口。本模块不叫 minio.py，避免 from minio import Minio 导入到自己。
# core.errors.BusinessError：关键配置被设成空字符串时 400；连接或上传失败时 502。
# storage.base.StorageStrategy：MinIO 存储实现 upload。
# storage.naming.join_public_url：拼 http://主机:端口/桶/对象名。

"""MinIO 存储。默认连本机 Docker：API 9002，控制台 9003 不参与上传。"""

import json
import logging
import os
from io import BytesIO

from minio import Minio

from app.core.exceptions.errors import BusinessError
from app.core.storage.base import StorageStrategy
from app.core.storage.naming import join_public_url

logger = logging.getLogger(__name__)


def _endpoint_and_secure(raw: str, secure_flag: bool) -> tuple[str, bool]:
    """把环境变量里的地址收成 host:port，并决定是否用 TLS。

    MinIO 客户端不要带 http://。写了 https:// 时忽略 MINIO_SECURE，强制走 TLS。
    写了 http:// 时强制不走 TLS。只有没写协议时才看 MINIO_SECURE。
    """
    value = raw.strip().rstrip("/")
    if value.startswith("https://"):
        return value[len("https://") :], True
    if value.startswith("http://"):
        return value[len("http://") :], False
    return value, secure_flag


class MinioStorage(StorageStrategy):
    """上传到 MinIO 桶。第一次上传时补齐桶，并允许匿名读取对象。"""

    name = "minio"

    def __init__(self, client: Minio, bucket: str, public_base_url: str):
        """client 此时还没访问网络。建桶放在 upload，这样只创建对象、不上传的测试不会连容器。"""
        self._client = client
        self._bucket = bucket
        self._public_base_url = public_base_url
        # 同一实例里桶策略只设置一次。每个请求都会 new 一个策略，所以通常就是这一次上传。
        self._ready = False

    @classmethod
    def from_env(cls) -> "MinioStorage":
        """从环境变量创建客户端。四项都没填时，使用本机刚安装的 MinIO。

        默认地址 127.0.0.1:9002，账号 minioadmin / minioadmin，桶 student-upload，明文 HTTP。
        某项被设成空字符串时视为未配置，返回 400，不用这组默认值填回去。
        """
        endpoint_raw = os.getenv("MINIO_ENDPOINT", "127.0.0.1:9002").strip()
        access_key = os.getenv("MINIO_ACCESS_KEY", "minioadmin").strip()
        secret_key = os.getenv("MINIO_SECRET_KEY", "minioadmin").strip()
        bucket = os.getenv("MINIO_BUCKET", "student-upload").strip()
        secure = os.getenv("MINIO_SECURE", "false").strip().lower() in ("1", "true", "yes")
        if not all((endpoint_raw, access_key, secret_key, bucket)):
            raise BusinessError("MinIO 存储未配置", status_code=400)
        endpoint, secure = _endpoint_and_secure(endpoint_raw, secure)
        client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure)
        scheme = "https" if secure else "http"
        # 路径风格地址：主机、端口、桶、对象名。不是控制台 9003，也不是带签名的临时链接。
        return cls(client, bucket, f"{scheme}://{endpoint}/{bucket}")

    def _ensure_bucket(self) -> None:
        """桶不存在就创建，并允许任何人 GetObject。

        只 put_object、不设策略时，上传能成功，浏览器打开链接却是 403。
        策略每次上传前都会再写一次，避免桶是以前建的、当时还没公开读。
        """
        if self._ready:
            return
        if not self._client.bucket_exists(self._bucket):
            self._client.make_bucket(self._bucket)
        policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"AWS": ["*"]},
                    "Action": ["s3:GetObject"],
                    # 只放开对象读取。不包含列出桶里全部文件的 ListBucket。
                    "Resource": [f"arn:aws:s3:::{self._bucket}/*"],
                }
            ],
        }
        self._client.set_bucket_policy(self._bucket, json.dumps(policy))
        self._ready = True

    def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        """上传对象并返回公开地址。容器没启动或账号错误时返回 502。"""
        try:
            self._ensure_bucket()
            self._client.put_object(
                self._bucket,
                object_key,
                BytesIO(data),
                length=len(data),
                content_type=content_type,
            )
        except BusinessError:
            # 上面没有抛 BusinessError。留着是为了以后 _ensure_bucket 自己抛业务错误时不要被收成 502。
            raise
        except Exception:
            logger.exception("MinIO 上传失败，bucket=%s，object_key=%s", self._bucket, object_key)
            raise BusinessError("MinIO 上传失败", status_code=502) from None
        return join_public_url(self._public_base_url, object_key)
