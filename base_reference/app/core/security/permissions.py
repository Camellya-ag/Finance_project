# 导入用途说明
# fastapi.Depends、HTTPException、Request：把本函数声明为路由依赖，读取方法与路径，权限不足时抛出 403。
# sqlalchemy.ext.asyncio.AsyncSession：查询当前用户已拥有的权限码。
# core.rbac_catalog.ALLOW_LOGGED_IN、resolve_required_permission：按方法加路径解析所需权限；已登录即可的接口使用该哨兵。
# core.security.get_current_user：先确认登录。未登录由该依赖返回 401，本模块不改写这一结果。
# dao.rbac_dao.RbacRepository：读取用户权限码集合。
# database.get_db：为本依赖提供请求级数据库会话。
# model.users.User：当前登录用户的类型。

"""按请求路径校验权限码。未登录仍由 get_current_user 返回 401。"""

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security.rbac_catalog import ALLOW_LOGGED_IN, resolve_required_permission
from app.core.security.security import get_current_user
from app.modules.system.repository_rbac import RbacRepository
from app.core.database import get_db
from app.modules.system.models_users import User


async def enforce_route_permission(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    """异步路由依赖：按 HTTP 方法加路径查权限码，不满足则 403。

    未登录仍由 get_current_user 返回 401。目录里没有的路径视为拒绝，避免漏配后默认可访问。
    ALLOW_LOGGED_IN 只要求已经登录，不再核对权限码。
    所需权限是单个编码或一组编码时，用户拥有其中任一编码即通过。
    """
    required = resolve_required_permission(request.method, request.url.path)
    # 未登记的路径拒绝；已登录即可的路径到此放行。
    if required is None or required == ALLOW_LOGGED_IN:
        if required is None:
            raise HTTPException(status_code=403, detail="无访问权限")
        return current_user
    owned = await RbacRepository.permission_codes(db, current_user.id)
    # 单个编码与「满足其一」的一组编码都收成集合再比较。
    needed = {required} if isinstance(required, str) else set(required)
    if owned.isdisjoint(needed):
        raise HTTPException(status_code=403, detail="无访问权限")
    return current_user
