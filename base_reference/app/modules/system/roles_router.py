# 导入用途说明
# fastapi.APIRouter、Depends：注册路由并注入 RbacService。
# pydantic.Field：声明角色和权限请求体的字段约束。
# core.responses.Page、PageParams、ok、ok_page_from_page：分页参数和统一成功响应。
# presenters.permission_to_dict、role_option_to_dict、role_to_dict：组装权限、角色选项和角色详情。
# scheme.base.RequestModel：角色请求体的基类。
# service.rbac_service.RbacService、rbac_service：角色权限业务服务，以及把它注入路由的依赖。

"""角色与权限管理接口。"""

from fastapi import APIRouter, Depends
from pydantic import Field

from app.core.responses.responses import Page, PageParams, ok, ok_page_from_page
from app.shared.utils.mappers import permission_to_dict, role_option_to_dict, role_to_dict
from app.shared.types.base import RequestModel
from app.modules.system.service_rbac import RbacService, rbac_service

# 角色路由和权限目录都只接收参数，调用 RbacService，用 Presenter 组装响应。
# 不导入 DAO，不直接 Depends(get_db)；数据库会话由 rbac_service 依赖取得。
# 这些路由都访问数据库，因此是 async def，并 await Service。
router = APIRouter(prefix="/roles", tags=["角色管理"])
permissions_router = APIRouter(prefix="/permissions", tags=["权限"])


class RoleCreate(RequestModel):
    """新建角色时提交的编码和名称。"""
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    name: str = Field(min_length=1, max_length=50)


class RoleUpdate(RequestModel):
    """修改角色时提交的新名称。"""
    name: str = Field(min_length=1, max_length=50)


class RolePermissionsUpdate(RequestModel):
    """替换角色权限时提交的权限编号列表。"""
    permission_ids: list[int] = Field(default_factory=list)


@router.get("/options", summary="可分配角色")
async def list_role_options(rbac: RbacService = Depends(rbac_service)):
    """返回可以分配给用户的角色。

    成功状态码 200。本接口不自行抛出 404/500。
    """
    roles = await rbac.list_role_options()
    # 角色选项交给 Presenter 组装。
    return ok([role_option_to_dict(role) for role in roles])


@router.get("", summary="角色列表")
async def list_roles(paging: PageParams = Depends(), rbac: RbacService = Depends(rbac_service)):
    """分页查询角色及其权限。

    成功状态码 200。本接口不自行抛出 404/500。
    """
    pairs, total = await rbac.list_roles(paging.page, paging.size)
    items = [role_to_dict(role, permissions) for role, permissions in pairs]
    return ok_page_from_page(Page.of(items, total, paging))


@router.post("", status_code=201, summary="新建角色")
async def create_role(body: RoleCreate, rbac: RbacService = Depends(rbac_service)):
    """新建角色。

    成功状态码 201。本接口不自行抛出 404/500；编码冲突时由 RbacService 抛出。
    """
    role, permissions = await rbac.create_role(body.code, body.name)
    return ok(role_to_dict(role, permissions), code=201, message="创建成功")


@router.patch("/{role_id}", summary="修改角色名称")
async def update_role(role_id: int, body: RoleUpdate, rbac: RbacService = Depends(rbac_service)):
    """修改角色名称。

    成功状态码 200。本接口不自行抛出 404/500；角色不存在时由 RbacService 抛出。
    """
    role, permissions = await rbac.update_role_name(role_id, body.name)
    return ok(role_to_dict(role, permissions))


@router.delete("/{role_id}", summary="删除角色")
async def delete_role(role_id: int, rbac: RbacService = Depends(rbac_service)):
    """删除角色。

    成功状态码 200。本接口不自行抛出 404/500；角色不存在、属于内置角色或仍有用户绑定时由 RbacService 抛出。
    """
    await rbac.delete_role(role_id)
    return ok(message="删除成功")


@router.put("/{role_id}/permissions", summary="分配角色权限")
async def assign_permissions(role_id: int, body: RolePermissionsUpdate, rbac: RbacService = Depends(rbac_service)):
    """用请求体中的权限列表替换该角色的权限。

    成功状态码 200。本接口不自行抛出 404/500；角色或权限无效时由 RbacService 抛出。
    """
    role, permissions = await rbac.replace_role_permissions(role_id, body.permission_ids)
    return ok(role_to_dict(role, permissions))


@permissions_router.get("", summary="权限目录")
async def list_permissions(rbac: RbacService = Depends(rbac_service)):
    """返回全部权限目录。

    成功状态码 200。本接口不自行抛出 404/500。
    """
    rows = await rbac.list_permissions()
    return ok([permission_to_dict(row) for row in rows])
