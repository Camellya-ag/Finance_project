# 导入用途说明
# model.rbac.Permission、Role：角色与权限。这些模型没有 relationship，列表由调用方传入。
# model.users.User：用户摘要。角色同样由调用方传入。

"""ORM → 接口字典（用户 / 角色 / 权限 展示）。"""

from app.modules.system.models_rbac import Permission, Role
from app.modules.system.models_users import User


def user_to_dict(user: User, roles: list[Role]) -> dict:
    """用户摘要。角色列表由调用方传入；用户模型没有角色 relationship，这里不访问关联。"""
    return {
        "id": user.id,
        "username": user.username,
        "roles": [{"id": role.id, "code": role.code, "name": role.name} for role in roles],
    }


def role_option_to_dict(role: Role) -> dict:
    """分配角色时的下拉项，只含编号、编码和名称。"""
    return {"id": role.id, "code": role.code, "name": role.name}


def permission_to_dict(permission: Permission) -> dict:
    """权限列表项。module 供前端按功能分组，不在这里拼路由。"""
    return {
        "id": permission.id,
        "code": permission.code,
        "name": permission.name,
        "module": permission.module,
    }


def role_to_dict(role: Role, permissions: list[Permission]) -> dict:
    """角色详情。权限由调用方查好传入；角色模型没有权限 relationship。"""
    return {
        "id": role.id,
        "code": role.code,
        "name": role.name,
        "is_builtin": role.is_builtin,
        "permissions": [permission_to_dict(permission) for permission in permissions],
    }
