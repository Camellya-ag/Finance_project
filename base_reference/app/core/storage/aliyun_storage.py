# 导入用途说明
# logging：上传失败时记错误日志。
# os：读取阿里云密钥、地域节点和桶名。
# urllib.parse.urlparse：从节点地址拆出协议和主机。
# core.errors.BusinessError：未配置或上传失败时抛出。
# storage.base.StorageStrategy：阿里云存储实现这个接口。
# storage.naming.join_public_url：拼公开对象地址。

"""阿里云 OSS 存储。密钥未配置时直接拒绝，不访问外网。"""

import logging
import os
from urllib.parse import urlparse

from app.core.exceptions.errors import BusinessError
from app.core.storage.base import StorageStrategy
from app.core.storage.naming import join_public_url

logger = logging.getLogger(__name__)


def aliyun_public_base(endpoint: str, bucket: str, explicit: str) -> str:
    """公开前缀。调用方指定了就用指定值，否则把桶名放在节点主机前面。"""
    if explicit.strip():
        return explicit.strip().rstrip("/")
    raw = endpoint.strip()
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = parsed.netloc
    if host.startswith(bucket + "."):
        return f"{parsed.scheme}://{host}"
    return f"{parsed.scheme}://{bucket}.{host}"


class AliyunStorage(StorageStrategy):
    """上传到阿里云 OSS，并把对象设为公开读。"""

    name = "aliyun"

    def __init__(self, bucket, public_base_url: str):
        """bucket 是 oss2.Bucket 或测试用的同名对象。"""
        self._bucket = bucket
        self._public_base_url = public_base_url

    @classmethod
    def from_env(cls) -> "AliyunStorage":
        """读取阿里云配置。四项缺任意一项都视为未配置。"""
        key_id = os.getenv("ALIYUN_OSS_ACCESS_KEY_ID", "").strip()
        secret = os.getenv("ALIYUN_OSS_ACCESS_KEY_SECRET", "").strip()
        endpoint = os.getenv("ALIYUN_OSS_ENDPOINT", "").strip()
        bucket_name = os.getenv("ALIYUN_OSS_BUCKET", "").strip()
        if not all((key_id, secret, endpoint, bucket_name)):
            raise BusinessError("阿里云存储未配置", status_code=400)
        import oss2

        auth = oss2.Auth(key_id, secret)
        bucket = oss2.Bucket(auth, endpoint, bucket_name)
        public_base = aliyun_public_base(
            endpoint,
            bucket_name,
            os.getenv("ALIYUN_OSS_PUBLIC_BASE_URL", ""),
        )
        return cls(bucket, public_base)

    def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        """上传后把该对象设为 public-read，再返回公开地址。"""
        try:
            result = self._bucket.put_object(
                object_key,
                data,
                headers={"Content-Type": content_type},
            )
            status = getattr(result, "status", 200)
            if status >= 300:
                raise BusinessError("阿里云上传失败", status_code=502)
            self._bucket.put_object_acl(object_key, "public-read")
        except BusinessError:
            raise
        except Exception:
            logger.exception("阿里云上传失败，object_key=%s", object_key)
            raise BusinessError("阿里云上传失败", status_code=502) from None
        return join_public_url(self._public_base_url, object_key)
