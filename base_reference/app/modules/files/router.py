# 导入用途说明
# asyncio：MinIO、阿里云、七牛的 SDK 是同步的，用 to_thread 放到线程里等网络，避免占住事件循环。
# fastapi.APIRouter、Depends、File、Query、Request、UploadFile：注册路由、注入 FileService、读取 multipart 文件、可选存储名和当前请求的站点地址。
# core.responses.ok：把上传结果套进 code、message、data 信封。
# service.files_service.FileService、file_service：校验字节并按策略保存。工厂不取数据库会话。

"""文件上传接口。登录即可调用，不要求单独的权限码。

路由挂在 main.py 的业务依赖上，未登录由 get_current_user 返回 401。
权限目录把 POST /api/v1/files 标成已登录即可；没登记的新路径会被拒绝。
本文件不选择具体存储，也不写磁盘。
"""

import asyncio

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile

from app.core.responses.responses import ok
from app.modules.files.service import FileService, file_service

# 前缀接到 /api/v1 之后，完整路径是 POST /api/v1/files。
# 打开已上传文件走的是 /upload，不在这个路由上，因此不再校验登录。
router = APIRouter(prefix="/files", tags=["文件上传"])


async def _read_limited(file: UploadFile, max_bytes: int) -> bytes:
    """按 1MB 一块读取，总量停在上限再加 1 字节。

    多出来的那 1 字节只用来让 Service 判断「超过限制」。
    一份几百 MB 的请求不会先全部进入内存再被拒绝。
    调用方中途断开时，read 返回空字节，循环结束，已读到的内容交给后续校验。
    """
    chunks: list[bytes] = []
    # 上限本身是允许的。多读 1 字节后，len(data) > max_bytes 才算超限。
    remaining = max_bytes + 1
    while remaining > 0:
        block = await file.read(min(1024 * 1024, remaining))
        if not block:
            break
        chunks.append(block)
        remaining -= len(block)
    return b"".join(chunks)


@router.post("", summary="上传文件")
async def upload_file(
    request: Request,
    file: UploadFile = File(..., description="要上传的文件"),
    storage: str | None = Query(
        None,
        description="local、minio、aliyun、qiniu。不传则使用 UPLOAD_STORAGE，默认 local",
    ),
    files: FileService = Depends(file_service),
):
    """保存一个文件并返回公开地址。

    表单字段名必须是 file。storage 只影响这一次请求，不改环境变量里的默认存储。
    成功状态码 200。空文件返回 422，超过大小限制返回 413。
    存储名不支持返回 422；云存储未配置返回 400；云存储上传失败返回 502。
    本地磁盘写失败返回 500。这些失败都由 FileService 或策略抛出 BusinessError。
    """
    data = await _read_limited(file, files.max_bytes)
    # 本地公开地址跟着这一次请求的站点走，例如 http://127.0.0.1:8000/upload。
    # 云策略忽略这个前缀，各自用桶或域名拼地址。
    public_base_url = str(request.base_url).rstrip("/") + "/upload"
    # FileService.upload 和三种云 SDK 都是同步调用。放进线程后，等待磁盘或网络时事件循环还能处理别的请求。
    stored = await asyncio.to_thread(
        files.upload,
        original_name=file.filename or "",
        content_type=file.content_type,
        data=data,
        storage=storage,
        public_base_url=public_base_url,
    )
    return ok(stored)
