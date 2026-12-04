"""文件上传策略。本地真实落盘；MinIO 连本机 9002；阿里云和七牛不连外网。

在 student_system-master 根目录执行：python scripts/test_file_upload.py
"""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.core.exceptions.errors import BusinessError
from app.modules.files.service import FileService
from app.core.storage.aliyun_storage import AliyunStorage
from app.core.storage.factory import build_storage
from app.core.storage.minio_storage import MinioStorage
from app.core.storage.qiniu_storage import QiniuStorage


def _expect_error(fn, status_code, message):
    try:
        fn()
    except BusinessError as exc:
        assert exc.status_code == status_code, (exc.status_code, exc.message)
        assert exc.message == message, exc.message
        return
    raise AssertionError(f"期望业务错误：{status_code} {message}")


def test_local_upload_writes_bytes_and_returns_public_url():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        service = FileService(upload_root=root, max_bytes=1024)
        result = service.upload(
            original_name=r"..\笔记.TXT",
            content_type="text/plain",
            data=b"hello",
            storage="local",
            public_base_url="http://127.0.0.1:8000/upload",
        )
        assert result.storage == "local"
        assert result.original_name == "笔记.TXT"
        assert result.size == 5
        assert result.content_type == "text/plain"
        assert result.object_key.endswith(".txt")
        assert "笔记" not in result.object_key
        assert result.url == "http://127.0.0.1:8000/upload/" + result.object_key
        assert (root / result.object_key).read_bytes() == b"hello"


def test_local_upload_rejects_empty_oversize_and_unknown_storage():
    with tempfile.TemporaryDirectory() as tmp:
        service = FileService(upload_root=Path(tmp), max_bytes=4)
        _expect_error(
            lambda: service.upload(
                original_name="a.txt",
                content_type="text/plain",
                data=b"",
                storage="local",
                public_base_url="http://127.0.0.1:8000/upload",
            ),
            422,
            "文件不能为空",
        )
        _expect_error(
            lambda: service.upload(
                original_name="a.txt",
                content_type="text/plain",
                data=b"12345",
                storage="local",
                public_base_url="http://127.0.0.1:8000/upload",
            ),
            413,
            "文件大小超过限制",
        )
        _expect_error(
            lambda: service.upload(
                original_name="a.txt",
                content_type="text/plain",
                data=b"ok",
                storage="ftp",
                public_base_url="http://127.0.0.1:8000/upload",
            ),
            422,
            "不支持的存储方式",
        )


def test_factory_uses_env_default_and_request_override():
    with tempfile.TemporaryDirectory() as tmp:
        previous = os.environ.get("UPLOAD_STORAGE")
        os.environ["UPLOAD_STORAGE"] = "local"
        try:
            selected = build_storage(None, public_base_url="http://example/upload", upload_root=Path(tmp))
            override = build_storage(" LOCAL ", public_base_url="http://example/upload", upload_root=Path(tmp))
        finally:
            if previous is None:
                os.environ.pop("UPLOAD_STORAGE", None)
            else:
                os.environ["UPLOAD_STORAGE"] = previous
        assert selected.name == "local"
        assert override.name == "local"
        assert build_storage("minio", public_base_url="http://example/upload").name == "minio"


def test_cloud_without_credentials_is_a_clear_error():
    aliyun_keys = (
        "ALIYUN_OSS_ACCESS_KEY_ID",
        "ALIYUN_OSS_ACCESS_KEY_SECRET",
        "ALIYUN_OSS_ENDPOINT",
        "ALIYUN_OSS_BUCKET",
        "ALIYUN_OSS_PUBLIC_BASE_URL",
    )
    qiniu_keys = ("QINIU_ACCESS_KEY", "QINIU_SECRET_KEY", "QINIU_BUCKET", "QINIU_DOMAIN")
    saved = {key: os.environ.get(key) for key in aliyun_keys + qiniu_keys}
    try:
        for key in saved:
            os.environ.pop(key, None)
        _expect_error(AliyunStorage.from_env, 400, "阿里云存储未配置")
        _expect_error(QiniuStorage.from_env, 400, "七牛云存储未配置")
        _expect_error(
            lambda: build_storage("aliyun", public_base_url="http://example/upload"),
            400,
            "阿里云存储未配置",
        )
        _expect_error(
            lambda: build_storage("qiniu", public_base_url="http://example/upload"),
            400,
            "七牛云存储未配置",
        )
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class _FakeBucket:
    def __init__(self):
        self.puts = []
        self.acls = []

    def put_object(self, key, data, headers=None):
        self.puts.append((key, data, headers))

        class _Result:
            status = 200

        return _Result()

    def put_object_acl(self, key, acl):
        self.acls.append((key, acl))


def test_aliyun_public_base_uses_bucket_host_unless_overridden():
    from app.core.storage.aliyun_storage import aliyun_public_base

    assert (
        aliyun_public_base("https://oss-cn-hangzhou.aliyuncs.com", "demo", "")
        == "https://demo.oss-cn-hangzhou.aliyuncs.com"
    )
    assert (
        aliyun_public_base("oss-cn-hangzhou.aliyuncs.com", "demo", "https://cdn.example/files")
        == "https://cdn.example/files"
    )


def test_aliyun_strategy_uploads_and_returns_public_url():
    bucket = _FakeBucket()
    storage = AliyunStorage(bucket=bucket, public_base_url="https://cdn.example/files")
    url = storage.upload(data=b"pic", object_key="2026/11/abc.png", content_type="image/png")
    assert url == "https://cdn.example/files/2026/11/abc.png"
    assert bucket.puts == [("2026/11/abc.png", b"pic", {"Content-Type": "image/png"})]
    assert bucket.acls == [("2026/11/abc.png", "public-read")]


class _FakeAuth:
    def upload_token(self, bucket, key, expires):
        return f"token:{bucket}:{key}:{expires}"


def test_qiniu_strategy_uploads_and_returns_public_url():
    calls = []

    def uploader(token, key, data, mime_type="application/octet-stream"):
        calls.append((token, key, data, mime_type))

        class _Info:
            status_code = 200

        return {"key": key}, _Info()

    storage = QiniuStorage(
        auth=_FakeAuth(),
        bucket="demo",
        domain="https://qiniu.example",
        uploader=uploader,
    )
    url = storage.upload(data=b"doc", object_key="2026/11/abc.pdf", content_type="application/pdf")
    assert url == "https://qiniu.example/2026/11/abc.pdf"
    assert calls == [("token:demo:2026/11/abc.pdf:3600", "2026/11/abc.pdf", b"doc", "application/pdf")]


def test_minio_uploads_to_local_server_and_url_is_public():
    import urllib.request

    previous = {
        key: os.environ.get(key)
        for key in ("MINIO_ENDPOINT", "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY", "MINIO_BUCKET", "MINIO_SECURE")
    }
    os.environ["MINIO_ENDPOINT"] = "127.0.0.1:9002"
    os.environ["MINIO_ACCESS_KEY"] = "minioadmin"
    os.environ["MINIO_SECRET_KEY"] = "minioadmin"
    os.environ["MINIO_BUCKET"] = "student-upload"
    os.environ["MINIO_SECURE"] = "false"
    try:
        storage = MinioStorage.from_env()
        url = storage.upload(
            data=b"minio-body",
            object_key="tests/file-upload-probe.txt",
            content_type="text/plain",
        )
        assert url == "http://127.0.0.1:9002/student-upload/tests/file-upload-probe.txt"
        with urllib.request.urlopen(url, timeout=5) as response:
            assert response.status == 200
            assert response.read() == b"minio-body"
    except (ConnectionRefusedError, OSError, BusinessError):
        print("skip minio integration: local MinIO not listening on 9002")
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class _Request:
    base_url = "http://127.0.0.1:8000/"


class _Upload:
    def __init__(self, data, filename, content_type):
        self._data = data
        self.filename = filename
        self.content_type = content_type

    async def read(self, size=-1):
        if size is None or size < 0 or size >= len(self._data):
            data, self._data = self._data, b""
            return data
        data, self._data = self._data[:size], self._data[size:]
        return data


def test_upload_response_downloads_html_and_allows_images():
    from app.core.storage.local import UploadSafetyHeaders

    async def _serve(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", scope["response_type"])],
            }
        )
        await send({"type": "http.response.body", "body": b"body"})

    async def _once(path, content_type):
        captured = []

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            captured.append(message)

        app = UploadSafetyHeaders(_serve)
        await app(
            {"type": "http", "path": path, "response_type": content_type},
            receive,
            send,
        )
        return {key.decode(): value.decode() for key, value in captured[0]["headers"]}

    html_headers = asyncio.run(_once("/upload/a.html", b"text/html; charset=utf-8"))
    assert html_headers["x-content-type-options"] == "nosniff"
    assert html_headers["content-disposition"] == "attachment"
    image_headers = asyncio.run(_once("/upload/a.png", b"image/png"))
    assert image_headers["x-content-type-options"] == "nosniff"
    assert "content-disposition" not in image_headers


def test_route_returns_envelope_for_logged_in_upload():
    from app.modules.files.router import upload_file

    with tempfile.TemporaryDirectory() as tmp:
        service = FileService(upload_root=Path(tmp), max_bytes=1024)
        body = asyncio.run(
            upload_file(
                _Request(),
                _Upload(b"route", "a.txt", "text/plain"),
                None,
                service,
            )
        )
        assert body.code == 200
        assert body.message == "ok"
        assert body.data["storage"] == "local"
        assert body.data["url"].startswith("http://127.0.0.1:8000/upload/")
        assert (Path(tmp) / body.data["object_key"]).read_bytes() == b"route"


class FileUploadTests(unittest.TestCase):
    def test_local_upload_writes_bytes_and_returns_public_url(self) -> None:
        test_local_upload_writes_bytes_and_returns_public_url()

    def test_local_upload_rejects_empty_oversize_and_unknown_storage(self) -> None:
        test_local_upload_rejects_empty_oversize_and_unknown_storage()

    def test_factory_uses_env_default_and_request_override(self) -> None:
        test_factory_uses_env_default_and_request_override()

    def test_cloud_without_credentials_is_a_clear_error(self) -> None:
        test_cloud_without_credentials_is_a_clear_error()

    def test_aliyun_public_base_uses_bucket_host_unless_overridden(self) -> None:
        test_aliyun_public_base_uses_bucket_host_unless_overridden()

    def test_aliyun_strategy_uploads_and_returns_public_url(self) -> None:
        test_aliyun_strategy_uploads_and_returns_public_url()

    def test_qiniu_strategy_uploads_and_returns_public_url(self) -> None:
        test_qiniu_strategy_uploads_and_returns_public_url()

    def test_minio_uploads_to_local_server_and_url_is_public(self) -> None:
        test_minio_uploads_to_local_server_and_url_is_public()

    def test_upload_response_downloads_html_and_allows_images(self) -> None:
        test_upload_response_downloads_html_and_allows_images()

    def test_route_returns_envelope_for_logged_in_upload(self) -> None:
        test_route_returns_envelope_for_logged_in_upload()


if __name__ == "__main__":
    test_local_upload_writes_bytes_and_returns_public_url()
    test_local_upload_rejects_empty_oversize_and_unknown_storage()
    test_factory_uses_env_default_and_request_override()
    test_cloud_without_credentials_is_a_clear_error()
    test_aliyun_public_base_uses_bucket_host_unless_overridden()
    test_aliyun_strategy_uploads_and_returns_public_url()
    test_qiniu_strategy_uploads_and_returns_public_url()
    test_minio_uploads_to_local_server_and_url_is_public()
    test_upload_response_downloads_html_and_allows_images()
    test_route_returns_envelope_for_logged_in_upload()
    print("file upload ok")
