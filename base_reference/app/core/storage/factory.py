# 导入用途说明
# os：请求没指定存储时读取 UPLOAD_STORAGE。
# pathlib.Path：本地策略的落盘目录。云策略不使用它。
# core.errors.BusinessError：名字不是四种存储之一时抛出 422。
# storage.aliyun_storage.AliyunStorage：阿里云策略。配置不全时 from_env 自己抛 400。
# storage.local.LocalStorage、default_upload_root：本地策略；没传目录时用后端 upload/。
# storage.minio_storage.MinioStorage：MinIO 策略。默认连本机 9002。
# storage.qiniu_storage.QiniuStorage：七牛策略。配置不全时 from_env 自己抛 400。

"""按名称创建存储策略。名称为空时使用 UPLOAD_STORAGE，默认 local。

新增一种存储时改这里和对应的策略类。FileService 的空文件、大小限制不用跟着改。
"""

import os
from pathlib import Path

from app.core.exceptions.errors import BusinessError
from app.core.storage.aliyun_storage import AliyunStorage
from app.core.storage.base import StorageStrategy
from app.core.storage.local import LocalStorage, default_upload_root
from app.core.storage.minio_storage import MinioStorage
from app.core.storage.qiniu_storage import QiniuStorage


def build_storage(
    name: str | None,
    *,
    public_base_url: str,
    upload_root: Path | None = None,
) -> StorageStrategy:
    """创建这一次上传使用的策略。调用方每个请求可以换一种，不会改写环境变量。

    name 去掉首尾空格并转成小写，因此「 LOCAL 」仍是本地。
    没传 name 时读 UPLOAD_STORAGE；环境变量也没有则用 local，保证不配云也能上传。
    public_base_url 只给本地策略拼「当前站点 + /upload」。云策略用自己的桶或域名。
    upload_root 只给本地策略。测试用临时目录，正式请求用后端 upload/。
    """
    selected = name if name is not None else os.getenv("UPLOAD_STORAGE", "local")
    selected = selected.strip().lower()
    if selected == "local":
        return LocalStorage(upload_root or default_upload_root(), public_base_url)
    # 云策略的 from_env 只读配置、建客户端，此时还不一定访问网络。
    # MinIO 在第一次 upload 时建桶；阿里云、七牛缺配置会在这里返回 400。
    if selected == "minio":
        return MinioStorage.from_env()
    if selected == "aliyun":
        return AliyunStorage.from_env()
    if selected == "qiniu":
        return QiniuStorage.from_env()
    raise BusinessError("不支持的存储方式", status_code=422)
