"""RBAC 数据访问（拷自基项目 repository_rbac.py 后修改，表设计 3.11）。

与基项目的差异：表名单数（sys_role / sys_permission / sys_user_role / sys_role_permission）；
主键 BIGINT；没有 is_deleted，角色"停用"用 status；解除绑定、撤销授权直接删除关联行；
去掉启动时的建表、ALTER、种子用户和旧列迁移（应用启动不做 DDL）。
本类只读写，不提交事务；规则和提交在 RbacService。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.model.entities import (
    BizWorkOrder,
    FinCustomerProfile,
    FinRiskAlert,
    SysPermission,
    SysRole,
    SysRolePermission,
    SysUser,
    SysUserRole,
)
from app.model.enums import ROLE_STATUS_ENABLED, USER_STATUS_ACTIVE, RoleCode


class RbacRepository:
    # 授权用的权限码查询在 core/security/policy.load_permission_codes，这里不重复实现

    # ---------------- 用户 ----------------
    @staticmethod
    async def get_user(db: AsyncSession, user_id: int) -> SysUser | None:
        return await db.get(SysUser, user_id)

    @staticmethod
    async def list_users(
        db: AsyncSession,
        *,
        user_type: str | None,
        employee_role: str | None,
        status: str | None,
        offset: int,
        limit: int,
    ) -> tuple[list[SysUser], int]:
        conds = []
        if user_type:
            conds.append(SysUser.user_type == user_type)
        if employee_role:
            conds.append(SysUser.employee_role == employee_role)
        if status:
            conds.append(SysUser.status == status)
        total = await db.scalar(select(func.count()).select_from(SysUser).where(*conds))
        users = (await db.scalars(select(SysUser).where(*conds).order_by(SysUser.id).offset(offset).limit(limit))).all()
        return list(users), int(total or 0)

    @staticmethod
    async def roles_of_users(db: AsyncSession, user_ids: Iterable[int]) -> dict[int, list[SysRole]]:
        ids = list(user_ids)
        out: dict[int, list[SysRole]] = defaultdict(list)
        if not ids:
            return out
        rows = (
            await db.execute(
                select(SysUserRole.user_id, SysRole)
                .join(SysRole, SysRole.id == SysUserRole.role_id)
                .where(SysUserRole.user_id.in_(ids))
                .order_by(SysRole.id)
            )
        ).all()
        for uid, role in rows:
            out[uid].append(role)
        return out

    @staticmethod
    async def user_role_links(db: AsyncSession, user_id: int) -> list[SysUserRole]:
        return list((await db.scalars(select(SysUserRole).where(SysUserRole.user_id == user_id))).all())

    @staticmethod
    async def add_user_roles(db: AsyncSession, user_id: int, role_ids: Iterable[int], granted_by: int | None) -> None:
        for rid in role_ids:
            db.add(SysUserRole(user_id=user_id, role_id=rid, granted_by=granted_by))
        await db.flush()

    @staticmethod
    async def delete_user_roles(db: AsyncSession, user_id: int, role_ids: Iterable[int]) -> None:
        ids = list(role_ids)
        if ids:
            await db.execute(
                delete(SysUserRole).where(SysUserRole.user_id == user_id, SysUserRole.role_id.in_(ids))
            )

    @staticmethod
    async def count_active_admins(db: AsyncSession, exclude_user_id: int | None = None) -> int:
        """状态正常、绑定了 admin 角色的员工人数（system 账号是禁用的，不计入）。"""
        stmt = (
            select(func.count(func.distinct(SysUser.id)))
            .select_from(SysUser)
            .join(SysUserRole, SysUserRole.user_id == SysUser.id)
            .join(SysRole, SysRole.id == SysUserRole.role_id)
            .where(SysRole.code == RoleCode.ADMIN, SysUser.status == USER_STATUS_ACTIVE)
        )
        if exclude_user_id is not None:
            stmt = stmt.where(SysUser.id != exclude_user_id)
        return int(await db.scalar(stmt) or 0)

    @staticmethod
    async def references_requiring_post(db: AsyncSession, user_id: int, employee_role: str) -> list[str]:
        """该员工作为某岗位被其他表引用的情况（逻辑外键的类型要求，表设计第二节）。

        改岗位前检查：仍有引用时改岗位会让 03_integrity_check.sql 出现类型不符。
        """
        checks: dict[str, list] = {
            "理财顾问": [("fin_customer_profile.advisor_id", FinCustomerProfile.advisor_id)],
            "客户经理": [("fin_customer_profile.manager_id", FinCustomerProfile.manager_id)],
            "风控专员": [("fin_risk_alert.handler_id", FinRiskAlert.handler_id)],
            "管理员": [("biz_work_order.reviewer_id", BizWorkOrder.reviewer_id)],
        }
        found = []
        for label, col in checks.get(employee_role, []):
            hit = await db.scalar(select(col).where(col == user_id).limit(1))
            if hit is not None:
                found.append(label)
        return found

    # ---------------- 角色 ----------------
    @staticmethod
    async def get_role(db: AsyncSession, role_id: int) -> SysRole | None:
        return await db.get(SysRole, role_id)

    @staticmethod
    async def get_roles(db: AsyncSession, role_ids: Iterable[int]) -> list[SysRole]:
        ids = list(role_ids)
        if not ids:
            return []
        return list((await db.scalars(select(SysRole).where(SysRole.id.in_(ids)))).all())

    @staticmethod
    async def get_role_by_code(db: AsyncSession, code: str) -> SysRole | None:
        return (await db.scalars(select(SysRole).where(SysRole.code == code))).first()

    @staticmethod
    async def list_roles(db: AsyncSession) -> list[SysRole]:
        return list((await db.scalars(select(SysRole).order_by(SysRole.id))).all())

    @staticmethod
    async def create_role(db: AsyncSession, code: str, name: str, remark: str | None) -> SysRole:
        role = SysRole(code=code, name=name, remark=remark, is_builtin=0, status=ROLE_STATUS_ENABLED)
        db.add(role)
        await db.flush()
        await db.refresh(role)
        return role

    @staticmethod
    async def user_ids_of_role(db: AsyncSession, role_id: int) -> list[int]:
        return list((await db.scalars(select(SysUserRole.user_id).where(SysUserRole.role_id == role_id))).all())

    # ---------------- 权限 ----------------
    @staticmethod
    async def list_permissions(db: AsyncSession) -> list[SysPermission]:
        return list((await db.scalars(select(SysPermission).order_by(SysPermission.module, SysPermission.id))).all())

    @staticmethod
    async def get_permissions(db: AsyncSession, permission_ids: Iterable[int]) -> list[SysPermission]:
        ids = list(permission_ids)
        if not ids:
            return []
        return list((await db.scalars(select(SysPermission).where(SysPermission.id.in_(ids)))).all())

    @staticmethod
    async def permissions_of_roles(db: AsyncSession, role_ids: Iterable[int]) -> dict[int, list[SysPermission]]:
        ids = list(role_ids)
        out: dict[int, list[SysPermission]] = defaultdict(list)
        if not ids:
            return out
        rows = (
            await db.execute(
                select(SysRolePermission.role_id, SysPermission)
                .join(SysPermission, SysPermission.id == SysRolePermission.permission_id)
                .where(SysRolePermission.role_id.in_(ids))
                .order_by(SysPermission.id)
            )
        ).all()
        for rid, perm in rows:
            out[rid].append(perm)
        return out

    @staticmethod
    async def role_permission_ids(db: AsyncSession, role_id: int) -> set[int]:
        stmt = select(SysRolePermission.permission_id).where(SysRolePermission.role_id == role_id)
        return set((await db.scalars(stmt)).all())

    @staticmethod
    async def add_role_permissions(
        db: AsyncSession, role_id: int, permission_ids: Iterable[int], granted_by: int | None
    ) -> None:
        for pid in permission_ids:
            db.add(SysRolePermission(role_id=role_id, permission_id=pid, granted_by=granted_by))
        await db.flush()

    @staticmethod
    async def delete_role_permissions(db: AsyncSession, role_id: int, permission_ids: Iterable[int]) -> None:
        ids = list(permission_ids)
        if ids:
            await db.execute(
                delete(SysRolePermission).where(
                    SysRolePermission.role_id == role_id, SysRolePermission.permission_id.in_(ids)
                )
            )
