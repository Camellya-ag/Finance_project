"""权限路由解析，不连数据库。在 base_fastapi_ai 根目录：python -m unittest tests.modules.test_rbac_resolve"""

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.core.security.rbac_catalog import ALLOW_LOGGED_IN, resolve_required_permission


def test_business_routes():
    cases = [
        ("GET", "/api/v1/users/me", ALLOW_LOGGED_IN),
        ("POST", "/api/v1/files", ALLOW_LOGGED_IN),
        ("POST", "/api/v1/files/", ALLOW_LOGGED_IN),
        ("GET", "/api/v1/dev/weather", ALLOW_LOGGED_IN),
        ("PUT", "/api/v1/users/8/roles", "user:assign-role"),
        ("PUT", "/api/v1/roles/2/permissions", "role:assign-permission"),
        ("GET", "/api/v1/roles/options", "user:assign-role"),
        ("GET", "/api/v1/permissions", "role:view"),
        ("GET", "/api/v1/deepseek/config", ALLOW_LOGGED_IN),
        ("POST", "/api/v1/deepseek/chat", ALLOW_LOGGED_IN),
        ("GET", "/api/v1/deepseek/memories", ALLOW_LOGGED_IN),
        ("POST", "/api/v1/auth/login", None),
    ]
    for method, path, expected in cases:
        actual = resolve_required_permission(method, path)
        assert actual == expected, (method, path, actual, expected)


class RbacRouteResolveTests(unittest.TestCase):
    def test_business_routes(self) -> None:
        test_business_routes()


if __name__ == "__main__":
    test_business_routes()
    print("rbac route resolve ok")
