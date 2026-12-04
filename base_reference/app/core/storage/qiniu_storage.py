# 导入用途说明
# logging：上传失败时记错误日志。
# os：读取七牛密钥、空间和访问域名。
# core.errors.BusinessError：未配置或上传失败时抛出。
# storage.base.StorageStrategy：七牛存储实现这个接口。
# storage.naming.join_public_url：拼公开对象地址。

"""七牛云存储。密钥或访问域名未配置时直接拒绝，不访问外网。"""

import logging
import os

from app.core.exceptions.errors import BusinessError
from app.core.storage.base import StorageStrategy
from app.core.storage.naming import join_public_url

logger = logging.getLogger(__name__)


def _domain_base(domain: str) -> str:
    """访问域名补上协议。已经带 http 或 https 的原样使用。"""
    value = domain.strip().rstrip("/")
    if "://" not in value:
        value = "https://" + value
    return value


class QiniuStorage(StorageStrategy):
    """用上传凭证把字节传到七牛空间，公开地址使用配置的访问域名。"""

    name = "qiniu"

    def __init__(self, auth, bucket: str, domain: str, uploader):
        """auth 负责签发上传凭证。uploader 默认是七牛 SDK 的 put_data。"""
        self._auth = auth
        self._bucket = bucket
        self._domain = domain.rstrip("/")
        self._uploader = uploader

    @classmethod
    def from_env(cls) -> "QiniuStorage":
        """读取七牛配置。密钥、空间、域名缺任意一项都视为未配置。"""
        access_key = os.getenv("QINIU_ACCESS_KEY", "").strip()
        secret_key = os.getenv("QINIU_SECRET_KEY", "").strip()
        bucket = os.getenv("QINIU_BUCKET", "").strip()
        domain = os.getenv("QINIU_DOMAIN", "").strip()
        if not all((access_key, secret_key, bucket, domain)):
            raise BusinessError("七牛云存储未配置", status_code=400)
        from qiniu import Auth, put_data

        return cls(Auth(access_key, secret_key), bucket, _domain_base(domain), put_data)

    def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        """签发一小时凭证并上传。七牛返回的状态不是 200 时视为失败。"""
        try:
            token = self._auth.upload_token(self._bucket, object_key, 3600)
            _ret, info = self._uploader(token, object_key, data, mime_type=content_type)
            if getattr(info, "status_code", 500) != 200:
                raise BusinessError("七牛云上传失败", status_code=502)
        except BusinessError:
            raise
        except Exception:
            logger.exception("七牛云上传失败，object_key=%s", object_key)
            raise BusinessError("七牛云上传失败", status_code=502) from None
        return join_public_url(self._domain, object_key)
