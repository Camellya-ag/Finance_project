# 导入用途说明
# __future__.annotations：推迟注解求值，返回类型可以直接写联合类型。
# re：把「方法 + 路径」规则编译成正则，按登记顺序匹配。

"""权限目录与路由所需权限（base_fastapi_ai 基座：用户 / 角色 / 文件 / AI）。"""

from __future__ import annotations

import re

# 权限种子：编码、展示名、所属模块。启动时写入权限表。
# 某条路由要不要这个编码，由下面的路径规则决定，不由本表推断。
# (code, name, module)
PERMISSION_CATALOG: tuple[tuple[str, str, str], ...] = (
    ("user:view", "查看用户", "用户管理"),
    ("user:assign-role", "分配角色", "用户管理"),
    ("role:view", "查看角色", "角色管理"),
    ("role:create", "新增角色", "角色管理"),
    ("role:update", "编辑角色", "角色管理"),
    ("role:delete", "删除角色", "角色管理"),
    ("role:assign-permission", "分配权限", "角色管理"),
    ("llm:logs", "查看大模型日志", "系统管理"),
)

# 已登录即可，不再要求权限码。
ALLOW_LOGGED_IN = "allow"

# 方法、路径正则、所需权限。同一资源上更具体的路径必须写在列表路径之前，否则会被短规则截走。
# 未命中时解析结果为空，路由依赖据此拒绝访问。
_RULES: tuple[tuple[str, re.Pattern[str], str | frozenset[str]], ...] = (
    ("GET", re.compile(r"^/api/v1/users/me/?$"), ALLOW_LOGGED_IN),
    ("POST", re.compile(r"^/api/v1/files/?$"), ALLOW_LOGGED_IN),
    ("GET", re.compile(r"^/api/v1/deepseek/config/?$"), ALLOW_LOGGED_IN),
    ("POST", re.compile(r"^/api/v1/deepseek/chat/?$"), ALLOW_LOGGED_IN),
    ("GET", re.compile(r"^/api/v1/deepseek/logs/[^/]+/?$"), "llm:logs"),
    ("GET", re.compile(r"^/api/v1/deepseek/sessions/?$"), ALLOW_LOGGED_IN),
    ("POST", re.compile(r"^/api/v1/deepseek/sessions/?$"), ALLOW_LOGGED_IN),
    ("GET", re.compile(r"^/api/v1/deepseek/sessions/[^/]+/?$"), ALLOW_LOGGED_IN),
    ("PUT", re.compile(r"^/api/v1/deepseek/sessions/[^/]+/?$"), ALLOW_LOGGED_IN),
    ("DELETE", re.compile(r"^/api/v1/deepseek/sessions/[^/]+/?$"), ALLOW_LOGGED_IN),
    ("GET", re.compile(r"^/api/v1/deepseek/memory/settings/?$"), ALLOW_LOGGED_IN),
    ("PUT", re.compile(r"^/api/v1/deepseek/memory/settings/?$"), ALLOW_LOGGED_IN),
    ("PUT", re.compile(r"^/api/v1/deepseek/memory/sessions/[^/]+/?$"), ALLOW_LOGGED_IN),
    ("GET", re.compile(r"^/api/v1/deepseek/memory/sessions/[^/]+/?$"), ALLOW_LOGGED_IN),
    ("DELETE", re.compile(r"^/api/v1/deepseek/memory/sessions/[^/]+/?$"), ALLOW_LOGGED_IN),
    ("POST", re.compile(r"^/api/v1/deepseek/memory/sessions/[^/]+/retry/?$"), ALLOW_LOGGED_IN),
    ("GET", re.compile(r"^/api/v1/deepseek/memories/?$"), ALLOW_LOGGED_IN),
    ("DELETE", re.compile(r"^/api/v1/deepseek/memories/[^/]+/?$"), ALLOW_LOGGED_IN),
    ("GET", re.compile(r"^/api/v1/dev/weather/?$"), ALLOW_LOGGED_IN),
    ("GET", re.compile(r"^/api/v1/users/?$"), "user:view"),
    ("PUT", re.compile(r"^/api/v1/users/\d+/roles/?$"), "user:assign-role"),
    ("GET", re.compile(r"^/api/v1/roles/options/?$"), "user:assign-role"),
    ("GET", re.compile(r"^/api/v1/roles/?$"), "role:view"),
    ("POST", re.compile(r"^/api/v1/roles/?$"), "role:create"),
    ("PATCH", re.compile(r"^/api/v1/roles/\d+/?$"), "role:update"),
    ("DELETE", re.compile(r"^/api/v1/roles/\d+/?$"), "role:delete"),
    ("PUT", re.compile(r"^/api/v1/roles/\d+/permissions/?$"), "role:assign-permission"),
    ("GET", re.compile(r"^/api/v1/permissions/?$"), "role:view"),
)


def editor_permission_codes() -> list[str]:
    """内置 editor 角色首次创建时写入的权限码。

    基座目录仅有用户/角色/日志类权限时可为空；需显式权限码的接口由管理员另行分配。
    """
    return [
        code
        for code, _name, _module in PERMISSION_CATALOG
        if not code.startswith(("user:", "role:", "llm:"))
    ]


def resolve_required_permission(method: str, path: str) -> str | frozenset[str] | None:
    """返回该请求需要的权限。ALLOW_LOGGED_IN 表示只校验登录。未登记的路径返回 None。"""
    # 权限按路径登记，查询串不参与匹配。
    normalized = path.split("?", 1)[0]
    # 去掉末尾斜杠，使带斜杠和不带斜杠共用一条规则；根路径保留。
    if len(normalized) > 1 and normalized.endswith("/"):
        normalized = normalized[:-1]
    for rule_method, pattern, permission in _RULES:
        # 方法不区分大小写；先登记的规则先命中。
        if rule_method == method.upper() and pattern.match(normalized):
            return permission
    return None
