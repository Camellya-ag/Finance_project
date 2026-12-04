# 导入用途说明
# logging：磁盘写失败时记异常栈。响应只返回「文件保存失败」，不带回系统路径。
# pathlib.Path：upload 目录，以及把对象名解析成相对路径。
# fastapi.staticfiles.StaticFiles：把 upload 挂到 /upload，知道地址即可 GET，不再走登录。
# starlette.datastructures.MutableHeaders：在静态响应发出前补安全响应头。
# core.errors.BusinessError：对象名含绝对路径或 .. 时 400；磁盘失败时 500。
# storage.base.StorageStrategy：本地存储实现 upload。
# storage.naming.join_public_url：用这一次请求的站点前缀拼公开地址。

"""本地磁盘存储，文件放在后端 upload/ 下。

upload/* 已在 .gitignore 里忽略，仓库只保留 upload/.gitkeep。
"""

import logging
from pathlib import Path

from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders

from app.core.exceptions.errors import BusinessError
from app.core.storage.base import StorageStrategy
from app.core.config.paths import PROJECT_ROOT, UPLOAD_ROOT
from app.core.storage.naming import join_public_url

logger = logging.getLogger(__name__)

# 这些类型可以在浏览器里直接看。网页和 SVG 除外，见 _NEVER_INLINE。
_INLINE_PREFIXES = ("image/", "audio/", "video/")
_INLINE_TYPES = {"text/plain", "application/pdf"}
# 和接口同站点。若让浏览器把 HTML、SVG 当页面执行，脚本就能读到这个站点的 Cookie。
_NEVER_INLINE = {"image/svg+xml", "text/html", "application/xhtml+xml"}


def default_upload_root() -> Path:
    """后端项目根目录下的 upload。

    本文件在 storage/ 里，parents[1] 是 student_system-master。
    不用当前工作目录，避免从别的目录启动 uvicorn 时写到意外位置。
    """
    return UPLOAD_ROOT


class LocalStorage(StorageStrategy):
    """把文件写到指定目录。公开地址由调用方传入的站点前缀决定，不写死 localhost。"""

    name = "local"

    def __init__(self, root: Path, public_base_url: str):
        """root 是落盘目录。public_base_url 形如 http://127.0.0.1:8000/upload。"""
        self._root = root
        self._public_base_url = public_base_url

    def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        """按对象名的相对路径写文件。content_type 不写入磁盘，打开时由扩展名决定响应类型。

        正式请求的对象名是年月加随机串。这里仍拒绝绝对路径和 ..，
        防止以后有人把外部字符串直接交给本方法，写到 upload 目录外面。
        """
        relative = Path(object_key)
        if relative.is_absolute() or ".." in relative.parts:
            raise BusinessError("对象名不合法", status_code=400)
        path = self._root / relative
        # 年月子目录第一次上传时还不存在。
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_bytes(data)
        except OSError:
            logger.exception("本地文件保存失败，object_key=%s", object_key)
            # from None 丢掉系统异常链，调用方只能看到固定文案。细节留在日志里。
            raise BusinessError("文件保存失败", status_code=500) from None
        return join_public_url(self._public_base_url, object_key)


def _inline_allowed(content_type: str) -> bool:
    """判断这个类型能不能在浏览器里打开，还是必须下载。

    先丢掉 charset 等参数，再比较主类型。
    image/svg+xml 虽然以 image/ 开头，仍然禁止内嵌，所以先查 _NEVER_INLINE。
    """
    base = content_type.split(";", 1)[0].strip().lower()
    if base in _NEVER_INLINE:
        return False
    return base.startswith(_INLINE_PREFIXES) or base in _INLINE_TYPES


class UploadSafetyHeaders:
    """给 /upload/ 的响应加 nosniff。不能内嵌的类型改为附件下载。

    这是 ASGI 中间件，只改响应头，不读取文件内容。
    MinIO 的地址在 9002，和本接口不同源，不受这个类影响。
    """

    def __init__(self, app):
        """保存内层应用。静态文件由挂在后面的 StaticFiles 产生响应。"""
        self.app = app

    async def __call__(self, scope, receive, send):
        """非 HTTP，或路径不是 /upload/ 开头的请求，原样转发。"""
        if scope["type"] != "http" or not scope.get("path", "").startswith("/upload/"):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            # 只在响应开始时改头。响应体原样送出。
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=message.setdefault("headers", []))
                # nosniff：浏览器按我们给的 Content-Type 处理，不根据内容再猜一次。
                headers["x-content-type-options"] = "nosniff"
                if not _inline_allowed(headers.get("content-type", "")):
                    headers["content-disposition"] = "attachment"
            await send(message)

        await self.app(scope, receive, send_with_headers)


def mount_local_uploads(app) -> None:
    """确保 upload 目录存在，并挂到 /upload。

    挂载点在 /api/v1 之外，打开文件不经过 get_current_user。
    目录要在挂载前创建，否则 StaticFiles 在目录不存在时无法启动。
    """
    root = default_upload_root()
    root.mkdir(parents=True, exist_ok=True)
    app.mount("/upload", StaticFiles(directory=root), name="upload")
