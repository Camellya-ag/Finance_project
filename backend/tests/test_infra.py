"""登录限流、健康检查、MinIO 适配器、init_db 的 SQL 处理。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.responses import JSONResponse

from app.core.middleware.request_limits import LoginRateLimit
from app.core.storage.minio_storage import MinioStorage
from app.core.storage.naming import archive_key, make_object_key
from app.service import health as health_mod
from scripts.init_db import render_accounts_sql, split_sql


# ---------------------------------------------------------------- 登录限流
async def _inner(scope, receive, send):
    await JSONResponse({"ok": True})(scope, receive, send)


async def test_login_rate_limit_blocks_after_limit():
    app = LoginRateLimit(_inner, limit=3, window=60, enabled=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        codes = [(await c.post("/api/auth/login")).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        resp = await c.post("/api/auth/login")
        assert resp.json()["code"] == 429 and int(resp.headers["Retry-After"]) >= 1
        # 其他路径、其他方法不限
        assert (await c.get("/api/auth/login")).status_code == 200
        assert (await c.post("/api/admin/roles")).status_code == 200


async def test_login_rate_limit_can_be_disabled():
    app = LoginRateLimit(_inner, limit=1, window=60, enabled=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert [(await c.post("/api/auth/login")).status_code for _ in range(3)] == [200, 200, 200]


def test_rate_limit_rejects_nonpositive_config():
    with pytest.raises(ValueError):
        LoginRateLimit(_inner, limit=0, window=60)


# ---------------------------------------------------------------- 健康检查
@pytest.mark.db
async def test_health_reports_five_components(client):
    resp = await client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert set(data["components"]) == {"mysql", "redis", "milvus", "neo4j", "minio"}
    assert set(data["components"].values()) <= {"up", "down"}
    assert data["status"] == ("ok" if all(v == "up" for v in data["components"].values()) else "degraded")


async def test_health_degraded_still_http_200(client, monkeypatch):
    async def boom():
        raise RuntimeError("x")

    async def fine():
        return None

    monkeypatch.setattr(
        health_mod, "CHECKS", {"mysql": fine, "redis": fine, "milvus": boom, "neo4j": fine, "minio": fine}
    )
    resp = await client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["status"] == "degraded" and data["components"]["milvus"] == "down"
    assert data["reasons"] == {"milvus": "RuntimeError"}


# ---------------------------------------------------------------- MinIO 适配器
class _FakeMinio:
    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.buckets: set[str] = set()
        self.policy_calls = 0

    def bucket_exists(self, b):
        return b in self.buckets

    def make_bucket(self, b):
        self.buckets.add(b)

    def set_bucket_policy(self, *_a):  # 不应被调用
        self.policy_calls += 1

    def put_object(self, b, k, stream, length, content_type):
        self.objects[(b, k)] = stream.read(length)

    def copy_object(self, b, k, source):
        self.objects[(b, k)] = self.objects[(source.bucket_name, source.object_name)]

    def remove_object(self, b, k):
        del self.objects[(b, k)]


async def test_minio_upload_private_and_archive():
    fake = _FakeMinio()
    storage = MinioStorage(fake, "wealth-docs")
    key = make_object_key("产品说明.PDF")
    assert key.endswith(".pdf") and "产品" not in key
    path = await storage.upload(data=b"hello", object_key=key, content_type="application/pdf")
    assert path == f"wealth-docs/{key}"
    assert fake.policy_calls == 0  # 不设匿名读策略
    new_path = await storage.move_to_archive(key)
    assert new_path == f"wealth-docs/archive/{key}"
    assert ("wealth-docs", key) not in fake.objects
    assert fake.objects[("wealth-docs", f"archive/{key}")] == b"hello"
    assert archive_key(f"archive/{key}") == f"archive/{key}"


# ---------------------------------------------------------------- init_db 的 SQL 处理
def test_split_sql_ignores_comments_and_quoted_semicolons():
    text = """
    -- 注释里有分号; 不拆
    CREATE TABLE a (x VARCHAR(8) COMMENT 'a;b', y INT); # 行尾注释;
    /* 块注释; */ INSERT INTO a VALUES ('it''s;', 1);
    SELECT "q;\\"x";
    """
    stmts = split_sql(text)
    assert len(stmts) == 3
    assert "COMMENT 'a;b'" in stmts[0]
    assert "'it''s;'" in stmts[1]


def test_split_real_schema_files():
    from app.core.config import BACKEND_ROOT

    schema = split_sql((BACKEND_ROOT / "sql" / "01_schema.sql").read_text(encoding="utf-8"))
    assert sum(s.upper().startswith("CREATE TABLE") for s in schema) == 15
    checks = split_sql((BACKEND_ROOT / "sql" / "03_integrity_check.sql").read_text(encoding="utf-8"))
    assert len(checks) == 2  # USE + 一条 UNION ALL


def test_render_accounts_sql_escapes_and_requires_passwords():
    text = "CREATE USER 'a'@'h' IDENTIFIED BY '${APP_RW_PASSWORD}'; X '${NL2SQL_RO_PASSWORD}';"
    out = render_accounts_sql(text, "p'w\\d", "ro")
    assert "${" not in out and "p\\'w\\\\d" in out
    with pytest.raises(Exception, match="为空"):
        render_accounts_sql(text, "", "ro")
    with pytest.raises(Exception, match="未替换"):
        render_accounts_sql(text + " ${OTHER}", "a", "b")
