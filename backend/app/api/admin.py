"""用户与角色管理（API 2.13，基项目差异清单 Q5）。只给管理员：权限码 system.user.view、system.role.manage。
另有置信度手动重算接口（API 2.11，admin.recalc，FR-706）。"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import BadRequestError
from app.core.mask import mask_id_card, mask_phone
from app.core.responses.responses import ApiResponse, PageData, PageParams
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.model.entities import SysPermission, SysRole, SysUser
from app.model.schemas import (
    AdminUserOut,
    PermissionGroup,
    PermissionOut,
    RoleBrief,
    RoleCreate,
    RoleOut,
    RolePermissionsReplace,
    RoleUpdate,
    UserRolesReplace,
)
from app.service.calibration import recalculate_with_lock
from app.service.rbac import RbacService

router = APIRouter(prefix="/api/admin", tags=["用户与角色管理"])

USER_VIEW = "system.user.view"
ROLE_MANAGE = "system.role.manage"
ADMIN_RECALC = "admin.recalc"

_MAX_ID = 2**63 - 1


def _role_brief(role: SysRole) -> RoleBrief:
    return RoleBrief(id=role.id, code=role.code, name=role.name, is_builtin=bool(role.is_builtin), status=role.status)


def _role_out(role: SysRole, perms: list[SysPermission]) -> RoleOut:
    return RoleOut(
        id=role.id,
        code=role.code,
        name=role.name,
        is_builtin=bool(role.is_builtin),
        status=role.status,
        remark=role.remark,
        permissions=[p.code for p in perms],
        create_time=role.create_time,
        update_time=role.update_time,
    )


def _user_out(user: SysUser, roles: list[SysRole]) -> AdminUserOut:
    return AdminUserOut(
        id=user.id,
        username=user.username,
        user_type=user.user_type,
        employee_role=user.employee_role,
        customer_level=user.customer_level,
        status=user.status,
        real_name=user.real_name,
        phone=mask_phone(user.phone),
        id_card=mask_id_card(user.id_card),
        last_login_time=user.last_login_time,
        create_time=user.create_time,
        roles=[_role_brief(r) for r in roles],
    )


@router.get("/users", response_model=ApiResponse[PageData[AdminUserOut]], summary="用户列表（掩码）")
async def list_users(
    page: PageParams = Depends(),
    user_type: Literal["CUSTOMER", "EMPLOYEE"] | None = Query(None),
    employee_role: Literal["理财顾问", "客户经理", "风控专员", "管理员", "内部员工"] | None = Query(None),
    status: Literal["正常", "禁用", "冻结", "注销"] | None = Query(None),
    principal: Principal = Depends(require_permission(USER_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    pairs, total = await RbacService(db, principal).list_users(
        user_type=user_type, employee_role=employee_role, status=status, offset=page.offset, limit=page.page_size
    )
    items = [_user_out(u, roles) for u, roles in pairs]
    return ApiResponse(data=PageData(items=items, total=total, page=page.page, page_size=page.page_size))


@router.put("/users/{user_id}/roles", response_model=ApiResponse[AdminUserOut], summary="替换用户的角色绑定")
async def replace_user_roles(
    body: UserRolesReplace,
    user_id: int = Path(gt=0, le=_MAX_ID),
    principal: Principal = Depends(require_permission(ROLE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    user, roles = await RbacService(db, principal).replace_user_roles(user_id, body.role_ids)
    return ApiResponse(data=_user_out(user, roles))


@router.get("/roles", response_model=ApiResponse[list[RoleOut]], summary="角色列表")
async def list_roles(
    principal: Principal = Depends(require_permission(ROLE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    pairs = await RbacService(db, principal).list_roles()
    return ApiResponse(data=[_role_out(r, perms) for r, perms in pairs])


@router.post("/roles", response_model=ApiResponse[RoleOut], summary="新建非内置角色")
async def create_role(
    body: RoleCreate,
    principal: Principal = Depends(require_permission(ROLE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    role, perms = await RbacService(db, principal).create_role(body.code, body.name, body.remark)
    return ApiResponse(data=_role_out(role, perms))


@router.patch("/roles/{role_id}", response_model=ApiResponse[RoleOut], summary="修改角色名称、备注、状态")
async def update_role(
    body: RoleUpdate,
    role_id: int = Path(gt=0, le=_MAX_ID),
    principal: Principal = Depends(require_permission(ROLE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    role, perms = await RbacService(db, principal).update_role(
        role_id, name=body.name, remark=body.remark, status=body.status, fields_set=set(body.model_fields_set)
    )
    return ApiResponse(data=_role_out(role, perms))


@router.put("/roles/{role_id}/permissions", response_model=ApiResponse[RoleOut], summary="替换角色的权限")
async def replace_role_permissions(
    body: RolePermissionsReplace,
    role_id: int = Path(gt=0, le=_MAX_ID),
    principal: Principal = Depends(require_permission(ROLE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    role, perms = await RbacService(db, principal).replace_role_permissions(role_id, body.permission_ids)
    return ApiResponse(data=_role_out(role, perms))


@router.get("/permissions", response_model=ApiResponse[list[PermissionGroup]], summary="权限码列表（按模块分组）")
async def list_permissions(
    principal: Principal = Depends(require_permission(ROLE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    groups: dict[str, list[PermissionOut]] = defaultdict(list)
    for p in await RbacService(db, principal).list_permissions():
        groups[p.module].append(PermissionOut.model_validate(p))
    return ApiResponse(data=[PermissionGroup(module=m, permissions=ps) for m, ps in groups.items()])


@router.post("/recalculate-confidence", response_model=ApiResponse[dict[str, Any]], summary="手动触发置信度重算")
async def recalculate_confidence(
    principal: Principal = Depends(require_permission(ADMIN_RECALC)),
    db: AsyncSession = Depends(get_db),
):
    """全量重算画像记忆单元的置信度（FR-706）。与每周日 03:00 定时任务共用一把 Redis 锁，
    运行中再触发返回 400"重算正在进行"（API 2.11）。"""
    result = await recalculate_with_lock(db)
    if result is None:
        raise BadRequestError("重算正在进行")
    return ApiResponse(data=result)
