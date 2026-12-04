"""已登录用户按权限码访问接口。在 base_fastapi_ai 根目录执行。"""

import asyncio
import re
import sys
import time
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.security.rbac_catalog import resolve_required_permission
from app.core.security.security import create_access_token
from app.core.database import engine, session_factory
from app.main import app
from app.modules.system.models_users import User

SKIP_PREFIXES = ("/api/v1/auth",)


def test_every_business_route_is_mapped():
    missing = []
    checked = 0
    # 当前 FastAPI 版本的 app.routes 包含延迟展开的路由；从 OpenAPI 读取实际接口。
    for path, operations in app.openapi()["paths"].items():
        methods = {method.upper() for method in operations if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}}
        if not path.startswith("/api/v1") or path.startswith(SKIP_PREFIXES):
            continue
        # 权限规则匹配具体路径，将路径参数替换为可匹配的示例值。
        concrete_path = re.sub(r"\{[^}]+\}", "1", path)
        for method in methods:
            checked += 1
            if resolve_required_permission(method, concrete_path) is None:
                missing.append(f"{method} {path}")
    assert checked > 0, "No business routes were checked"
    assert not missing, missing


async def _load_user_ids() -> tuple[int, int]:
    try:
        async with session_factory() as db:
            editor = (
                await db.scalars(select(User).where(User.username == "editor", User.is_deleted == 1))
            ).one()
            admin = (
                await db.scalars(select(User).where(User.username == "admin", User.is_deleted == 1))
            ).one()
            return editor.id, admin.id
    finally:
        await engine.dispose()


def test_editor_cannot_open_user_admin():
    editor_id, admin_id = asyncio.run(_load_user_ids())
    editor_token = create_access_token(editor_id)
    admin_token = create_access_token(admin_id)
    with TestClient(app) as client:
        editor_headers = {"Authorization": f"Bearer {editor_token}"}
        denied = client.get("/api/v1/users", headers=editor_headers)
        assert denied.status_code == 403, denied.text
        assert denied.json()["message"] == "无访问权限"
        me_editor = client.get("/api/v1/users/me", headers=editor_headers)
        assert me_editor.status_code == 200, me_editor.text
        anonymous = client.get("/api/v1/dev/weather", params={"city": "北京"})
        assert anonymous.status_code == 401
        me = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {admin_token}"})
        assert me.status_code == 200, me.text
        body = me.json()["data"]
        assert "admin" in body["roles"]
        assert "user:view" in body["permissions"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        created = client.post(
            "/api/v1/roles",
            headers=admin_headers,
            json={"code": f"a{int(time.time())}", "name": "临时审计"},
        )
        assert created.status_code == 201, created.text
        role_id = created.json()["data"]["id"]
        removed = client.delete(f"/api/v1/roles/{role_id}", headers=admin_headers)
        assert removed.status_code == 200, removed.text
        listed = client.get("/api/v1/users", params={"page": 1, "size": 100}, headers=admin_headers)
        assert listed.status_code == 200, listed.text
        saved: list[tuple[int, list[int]]] = []
        for item in listed.json()["data"]["items"]:
            if item["id"] == admin_id:
                continue
            if not any(role["code"] == "admin" for role in item["roles"]):
                continue
            saved.append((item["id"], [role["id"] for role in item["roles"]]))
            without_admin = [role["id"] for role in item["roles"] if role["code"] != "admin"]
            changed = client.put(
                f"/api/v1/users/{item['id']}/roles",
                headers=admin_headers,
                json={"role_ids": without_admin},
            )
            assert changed.status_code == 200, changed.text
        keep_admin = client.put(
            f"/api/v1/users/{admin_id}/roles",
            headers=admin_headers,
            json={"role_ids": []},
        )
        assert keep_admin.status_code == 400, keep_admin.text
        for user_id, role_ids in saved:
            restored = client.put(
                f"/api/v1/users/{user_id}/roles",
                headers=admin_headers,
                json={"role_ids": role_ids},
            )
            assert restored.status_code == 200, restored.text


class RbacAccessTests(unittest.TestCase):
    def test_every_business_route_is_mapped(self) -> None:
        test_every_business_route_is_mapped()

    def test_editor_cannot_open_user_admin(self) -> None:
        test_editor_cannot_open_user_admin()


if __name__ == "__main__":
    try:
        test_every_business_route_is_mapped()
        test_editor_cannot_open_user_admin()
        print("rbac access ok")
    finally:
        asyncio.run(engine.dispose())
