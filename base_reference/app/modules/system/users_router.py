# 导入用途说明
# fastapi.APIRouter、Depends：注册路由并注入当前用户和 RbacService。
# pydantic.Field：声明分配角色请求体里的角色编号列表。
# core.responses.Page、PageParams、ok、ok_page_from_page：分页参数和统一成功响应。
# core.security.get_current_user：取得当前登录用户，本模块不在这里打开数据库会话。
# model.users.User：当前用户的类型标注，不在本模块查表。
# presenters.user_to_dict：把用户和角色组装成接口响应。
# scheme.auth.UserMeResponse：当前用户信息的响应模型。
# scheme.base.RequestModel：分配角色请求体的基类。
# service.rbac_service.RbacService、rbac_service：用户与角色业务服务，以及把它注入路由的依赖。

"""当前登录用户与用户管理。"""

from fastapi import APIRouter, Depends
from pydantic import Field

from app.core.responses.responses import Page, PageParams, ok, ok_page_from_page
from app.core.security.security import get_current_user
from app.modules.system.models_users import User
from app.shared.utils.mappers import user_to_dict
from app.modules.auth.schemas import UserMeResponse
from app.shared.types.base import RequestModel
from app.modules.system.service_rbac import RbacService, rbac_service

# 接口只接收参数，调用 RbacService；列表和分配结果用 user_to_dict 组装，当前用户用响应模型组装。
# 不导入 DAO，不直接 Depends(get_db)。User 只标注当前用户类型。
# 下面的路由都访问数据库，因此是 async def，并 await RbacService。
router = APIRouter(prefix="/users", tags=["用户"])


class UserRolesUpdate(RequestModel):
    """提交要分配给用户的角色编号列表。"""
    role_ids: list[int] = Field(default_factory=list)


@router.get("/me", summary="当前用户信息")
async def read_users_me(current_user: User = Depends(get_current_user), rbac: RbacService = Depends(rbac_service)):
    """返回当前登录用户的用户名、角色和权限。

    成功状态码 200。本接口不自行抛出 404/500。当前用户由 get_current_user 注入。
    """
    return ok(
        UserMeResponse(
            username=current_user.username,
            roles=await rbac.role_codes(current_user.id),
            permissions=sorted(await rbac.permission_codes(current_user.id)),
        )
    )


@router.get("", summary="用户列表")
async def list_users(paging: PageParams = Depends(), rbac: RbacService = Depends(rbac_service)):
    """分页查询用户及其角色。

    成功状态码 200。本接口不自行抛出 404/500。
    """
    pairs, total = await rbac.list_users(paging.page, paging.size)
    # 用户和角色交给 Presenter 组装。
    items = [user_to_dict(user, roles) for user, roles in pairs]
    return ok_page_from_page(Page.of(items, total, paging))


@router.put("/{user_id}/roles", summary="为用户分配角色")
async def assign_user_roles(user_id: int, body: UserRolesUpdate, rbac: RbacService = Depends(rbac_service)):
    """用请求体中的角色列表替换该用户的角色。

    成功状态码 200。本接口不自行抛出 404/500；用户不存在或角色无效时由 RbacService 抛出。
    """
    user, roles = await rbac.replace_user_roles(user_id, body.role_ids)
    return ok(user_to_dict(user, roles))
