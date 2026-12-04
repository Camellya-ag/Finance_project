# 导入用途说明
# logging：成功时记下存储名、对象名和字节数，不记录文件内容。
# os：未传入上限时读取 UPLOAD_MAX_BYTES。
# pathlib.Path：测试可以把本地落盘目录指到临时文件夹。
# core.errors.BusinessError：空文件、超限；工厂还会用它拒绝未知存储名和未配置的云。
# scheme.files.FileUploadResult：成功响应 data 的字段。
# storage.factory.build_storage：按 local、minio、aliyun、qiniu 创建这一次的策略。
# storage.naming.make_object_key、original_basename：随机对象名，以及响应里要展示的原始文件名。

"""文件上传业务。校验文件后交给当前存储策略，不写数据库。

这里不出现某一种云的 SDK。换存储只改工厂返回的策略，空文件和大小限制保持不动。
"""

import logging
import os
from pathlib import Path

from app.core.exceptions.errors import BusinessError
from app.modules.files.schemas import FileUploadResult
from app.core.storage.factory import build_storage
from app.core.storage.naming import make_object_key, original_basename

logger = logging.getLogger(__name__)

# 10MB。环境变量 UPLOAD_MAX_BYTES 优先于这个默认值。
_DEFAULT_MAX_BYTES = 10 * 1024 * 1024


class FileService:
    """独立上传。不关联学生、就业或其他业务表，因此没有 DAO，也不提交事务。"""

    def __init__(self, upload_root: Path | None = None, max_bytes: int | None = None):
        """记下本地目录和大小上限。真正创建策略推迟到 upload，因为每次请求的存储名可能不同。

        upload_root 只传给本地策略；MinIO、阿里云、七牛忽略它。
        max_bytes 为空时读 UPLOAD_MAX_BYTES，环境变量也没有则用 10MB。
        测试传入小上限，避免为了断言 413 去构造 10MB 字节。
        """
        self.upload_root = upload_root
        if max_bytes is None:
            max_bytes = int(os.getenv("UPLOAD_MAX_BYTES", str(_DEFAULT_MAX_BYTES)))
        self.max_bytes = max_bytes

    def upload(
        self,
        *,
        original_name: str | None,
        content_type: str | None,
        data: bytes,
        storage: str | None,
        public_base_url: str,
    ) -> FileUploadResult:
        """校验后生成随机对象名并上传。本方法是同步的，由接口用 to_thread 调用。

        storage 为空时，工厂改读 UPLOAD_STORAGE，仍没有则用 local。
        内容类型为空时按二进制流保存，避免把 None 写进对象元数据。
        失败时抛出 BusinessError，不把 SDK 原始异常返回给调用方。
        """
        # 先看字节，再连接存储。空文件和超限不应该去创建桶或访问云。
        if not data:
            raise BusinessError("文件不能为空", status_code=422)
        if len(data) > self.max_bytes:
            raise BusinessError("文件大小超过限制", status_code=413)
        # 对象名不含原始文件名，避免重名，也避免别人靠文件名猜公开地址。
        object_key = make_object_key(original_name)
        saved_type = content_type or "application/octet-stream"
        strategy = build_storage(
            storage,
            public_base_url=public_base_url,
            upload_root=self.upload_root,
        )
        url = strategy.upload(data=data, object_key=object_key, content_type=saved_type)
        logger.info(
            "文件上传成功，storage=%s，object_key=%s，size=%s",
            strategy.name,
            object_key,
            len(data),
        )
        return FileUploadResult(
            storage=strategy.name,
            object_key=object_key,
            url=url,
            # 响应仍告诉调用方原来的文件名，但会去掉目录，只留最后一段。
            original_name=original_basename(original_name),
            size=len(data),
            content_type=saved_type,
        )


def file_service() -> FileService:
    """同步工厂。上传不访问数据库，接口依赖本函数，不使用 get_db。

    每次请求新建一个 FileService。它不持有网络连接，策略在 upload 里才创建。
    """
    return FileService()
