"""RBAC 业务规则与事务（拷自基项目 service_rbac.py 后修改，表设计 3.11、API 2.13）。

规则：
- 内置角色 5 个，code 与 name 固定，不能停用、不能改名；角色不提供删除，不用的改为"停用"。
- 每个用户恰好绑定 1 个内置角色：客户必须是 customer；员工必须是 4 个员工内置角色之一。
  员工换内置角色时，在同一事务里把 sys_user.employee_role 改成新角色的 name（Q8）。
- 员工仍被别的表按原岗位引用（如名下有客户）时，不允许换岗位，避免巡检出现类型不符。
- 至少保留一个状态正常的管理员；管理员角色必须保留 system.role.manage，防止把自己锁在外面。
- 绑定或授权的增删只动有变化的关联行，granted_by 记操作人；撤销直接删除关联行。
- 提交之后删除受影响用户的 perm:{user_id} 缓存，并写审计日志（NFR-13）。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError
from app.core.security import perm_cache
from app.core.security.audit import audit
from app.core.security.principal import Principal
from app.model.entities import SysPermission, SysRole, SysUser
from app.model.enums import (
    BUILTIN_ROLE_NAMES,
    EMPLOYEE_ROLE_CODES,
    ROLE_STATUS_DISABLED,
    ROLE_STATUS_ENABLED,
    RoleCode,
)
from app.service.rbac_repository import RbacRepository as Repo

ROLE_MANAGE_PERMISSION = "system.role.manage"


class RbacService:
    def __init__(self, db: AsyncSession, operator: Principal | None = None) -> None:
        self.db = db
        self.operator = operator

    @property
    def _operator_id(self) -> int | None:
        return self.operator.user_id if self.operator else None

    # ------------------------------------------------------------ 查询
    async def list_users(self, *, user_type, employee_role, status, offset: int, limit: int):
        users, total = await Repo.list_users(
            self.db, user_type=user_type, employee_role=employee_role, status=status, offset=offset, limit=limit
        )
        roles = await Repo.roles_of_users(self.db, [u.id for u in users])
        return [(u, roles.get(u.id, [])) for u in users], total

    async def list_roles(self) -> list[tuple[SysRole, list[SysPermission]]]:
        roles = await Repo.list_roles(self.db)
        perms = await Repo.permissions_of_roles(self.db, [r.id for r in roles])
        return [(r, perms.get(r.id, [])) for r in roles]

    async def list_permissions(self) -> list[SysPermission]:
        return await Repo.list_permissions(self.db)

    async def _role_with_permissions(self, role: SysRole) -> tuple[SysRole, list[SysPermission]]:
        perms = await Repo.permissions_of_roles(self.db, [role.id])
        return role, perms.get(role.id, [])

    async def _require_role(self, role_id: int) -> SysRole:
        role = await Repo.get_role(self.db, role_id)
        if role is None:
            raise NotFoundError("角色不存在")
        return role

    # ------------------------------------------------------------ 用户角色绑定
    async def replace_user_roles(self, user_id: int, role_ids: list[int]) -> tuple[SysUser, list[SysRole]]:
        user = await Repo.get_user(self.db, user_id)
        if user is None:
            raise NotFoundError("用户不存在")
        wanted_ids = list(dict.fromkeys(role_ids))
        roles = await Repo.get_roles(self.db, wanted_ids)
        if len(roles) != len(wanted_ids):
            raise BadRequestError("包含不存在的角色")
        if any(r.status != ROLE_STATUS_ENABLED for r in roles):
            raise BadRequestError("不能绑定已停用的角色")

        builtin = [r for r in roles if r.is_builtin]
        if len(builtin) != 1:
            raise BadRequestError("每个用户必须且只能绑定 1 个内置角色")
        new_builtin = builtin[0]

        old_employee_role = user.employee_role
        if user.user_type == "CUSTOMER":
            if new_builtin.code != RoleCode.CUSTOMER:
                raise BadRequestError("客户只能绑定内置角色 customer")
        else:
            if new_builtin.code not in EMPLOYEE_ROLE_CODES:
                raise BadRequestError("员工的内置角色必须是理财顾问、客户经理、风控专员、管理员或内部员工之一")
            new_post = BUILTIN_ROLE_NAMES[RoleCode(new_builtin.code)]
            if new_post != old_employee_role and old_employee_role:
                refs = await Repo.references_requiring_post(self.db, user.id, old_employee_role)
                if refs:
                    raise BadRequestError(f"该员工仍以「{old_employee_role}」身份被引用（{', '.join(refs)}），请先移交")

        current = {link.role_id for link in await Repo.user_role_links(self.db, user.id)}
        old_roles = {r.id: r for r in await Repo.get_roles(self.db, current)}
        new_codes = {r.code for r in roles}
        old_codes = {r.code for r in old_roles.values()}
        if (
            RoleCode.ADMIN in old_codes
            and RoleCode.ADMIN not in new_codes
            and await Repo.count_active_admins(self.db, exclude_user_id=user.id) == 0
        ):
            raise BadRequestError("至少保留一个状态正常的管理员")

        to_add = [rid for rid in wanted_ids if rid not in current]
        to_remove = [rid for rid in current if rid not in set(wanted_ids)]
        await Repo.delete_user_roles(self.db, user.id, to_remove)
        await Repo.add_user_roles(self.db, user.id, to_add, self._operator_id)

        if user.user_type == "EMPLOYEE":
            new_post = BUILTIN_ROLE_NAMES[RoleCode(new_builtin.code)]
            if user.employee_role != new_post:
                user.employee_role = new_post
                await self.db.flush()

        await self.db.commit()
        await perm_cache.invalidate([user.id])
        audit(
            "rbac.user_roles.replaced",
            operator_id=self._operator_id,
            user_id=user.id,
            added=sorted(to_add),
            removed=sorted(to_remove),
            employee_role_before=old_employee_role,
            employee_role_after=user.employee_role,
        )
        return user, sorted(roles, key=lambda r: r.id)

    # ------------------------------------------------------------ 角色
    async def create_role(self, code: str, name: str, remark: str | None):
        if await Repo.get_role_by_code(self.db, code) is not None:
            raise BadRequestError("角色编码已存在")
        role = await Repo.create_role(self.db, code, name.strip(), remark)
        await self.db.commit()
        audit("rbac.role.created", operator_id=self._operator_id, role_id=role.id, code=code)
        return role, []

    async def update_role(self, role_id: int, *, name: str | None, remark: str | None, status: str | None,
                          fields_set: set[str]):
        role = await self._require_role(role_id)
        changes: dict[str, tuple] = {}
        if "name" in fields_set and name is not None and name.strip() != role.name:
            if role.is_builtin:
                raise BadRequestError("内置角色不能改名")
            changes["name"] = (role.name, name.strip())
            role.name = name.strip()
        if "remark" in fields_set and remark != role.remark:
            changes["remark"] = (role.remark, remark)
            role.remark = remark
        status_changed = False
        if "status" in fields_set and status is not None and status != role.status:
            if role.is_builtin and status == ROLE_STATUS_DISABLED:
                raise BadRequestError("内置角色不能停用")
            changes["status"] = (role.status, status)
            role.status = status
            status_changed = True
        if changes:
            await self.db.flush()
            affected = await Repo.user_ids_of_role(self.db, role.id) if status_changed else []
            await self.db.commit()
            # update_time 由数据库 ON UPDATE 维护，提交后读回
            await self.db.refresh(role)
            if affected:
                await perm_cache.invalidate(affected)
            audit("rbac.role.updated", operator_id=self._operator_id, role_id=role.id, changes=changes)
        return await self._role_with_permissions(role)

    async def replace_role_permissions(self, role_id: int, permission_ids: list[int]):
        role = await self._require_role(role_id)
        wanted = list(dict.fromkeys(permission_ids))
        perms = await Repo.get_permissions(self.db, wanted)
        if len(perms) != len(wanted):
            raise BadRequestError("包含不存在的权限")
        if role.code == RoleCode.ADMIN and ROLE_MANAGE_PERMISSION not in {p.code for p in perms}:
            raise BadRequestError("管理员角色必须保留 system.role.manage")

        current = await Repo.role_permission_ids(self.db, role.id)
        to_add = [pid for pid in wanted if pid not in current]
        to_remove = [pid for pid in current if pid not in set(wanted)]
        await Repo.delete_role_permissions(self.db, role.id, to_remove)
        await Repo.add_role_permissions(self.db, role.id, to_add, self._operator_id)
        affected = await Repo.user_ids_of_role(self.db, role.id)
        await self.db.commit()
        await perm_cache.invalidate(affected)
        audit(
            "rbac.role_permissions.replaced",
            operator_id=self._operator_id,
            role_id=role.id,
            added=sorted(to_add),
            removed=sorted(to_remove),
            affected_users=len(affected),
        )
        return await self._role_with_permissions(role)
