"""单一授权函数 authorize（架构 4.2，NFR-11、NFR-12、NFR-13）。

    authorize(principal, action, resource=None, via_agent=None) -> None | raise ForbiddenError

三步判定，任何一步不过即拒绝并写审计：
1. 角色级：用户经 sys_user_role 绑定的"启用"角色，在 sys_role_permission 里的权限码必须包含 action。
   权限码集合缓存在 Redis perm:{user_id}（5 分钟），授权变更时删除。运行时不读 permissions.yaml。
2. Agent 能力上限：经对话进入（via_agent 非空）时，action 还必须在该 Agent 的 capabilities 里。
   本期还没有 Agent：AGENT_CAPABILITIES 为空，所以任何 via_agent 都被拒绝（失败即关闭）。
   D2 起各 Agent 用 register_agent_capabilities 登记自己的上限。
3. 对象级：resource 指向某个客户时，按岗位判定客户范围：
   客户 = 仅本人；理财顾问 = fin_customer_profile.advisor_id 是本人；客户经理 = manager_id 是本人；
   风控专员、管理员 = 全部客户。没有画像的客户对顾问和经理一律拒绝。
   内部员工 = 没有任何客户（OQ-38：只能查汇总统计），凡是指向某个客户的对象一律拒绝。

调用处：路由依赖 require_permission（直接接口）；AgentBase 授权钩子（D2）；领域服务写操作入口（防御性复核）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db, get_sessionmaker
from app.core.exceptions import ForbiddenError
from app.core.security import perm_cache
from app.core.security.audit import audit
from app.core.security.principal import Principal, get_principal
from app.model.entities import FinCustomerProfile, SysPermission, SysRole, SysRolePermission, SysUserRole
from app.model.enums import ROLE_STATUS_ENABLED, RoleCode


@dataclass(frozen=True)
class CustomerResource:
    """授权对象：某个客户（sys_user.id）。"""

    customer_id: int


# Agent 名称 → 能力上限（权限码集合）。本期为空，D2 起由各 Agent 登记
AGENT_CAPABILITIES: dict[str, frozenset[str]] = {}


def register_agent_capabilities(agent_name: str, capabilities: set[str] | frozenset[str]) -> None:
    AGENT_CAPABILITIES[agent_name] = frozenset(capabilities)


async def get_permission_codes(user_id: int, db: AsyncSession) -> set[str]:
    cached = await perm_cache.get_cached(user_id)
    if cached is not None:
        return cached
    codes = await load_permission_codes(db, user_id)
    await perm_cache.set_cached(user_id, codes)
    return codes


async def load_permission_codes(db: AsyncSession, user_id: int) -> set[str]:
    """从库里读用户经"启用"角色得到的权限码（不经缓存）。"""
    stmt = (
        select(SysPermission.code)
        .join(SysRolePermission, SysRolePermission.permission_id == SysPermission.id)
        .join(SysRole, SysRole.id == SysRolePermission.role_id)
        .join(SysUserRole, SysUserRole.role_id == SysRole.id)
        .where(SysUserRole.user_id == user_id, SysRole.status == ROLE_STATUS_ENABLED)
        .distinct()
    )
    return set((await db.scalars(stmt)).all())


def _deny(principal: Principal, action: str, resource: Any, via_agent: str | None, step: str, reason: str) -> None:
    audit(
        "authz.denied",
        user_id=principal.user_id,
        role=str(principal.role) if principal.role else None,
        action=action,
        resource=repr(resource) if resource is not None else None,
        via_agent=via_agent,
        step=step,
        reason=reason,
    )
    raise ForbiddenError("不允许执行该操作")


async def _in_customer_scope(principal: Principal, customer_id: int, db: AsyncSession) -> tuple[bool, str]:
    role = principal.role
    if role == RoleCode.CUSTOMER:
        return (principal.customer_id is not None and customer_id == principal.customer_id), "客户只能访问本人"
    if role in (RoleCode.RISK_OFFICER, RoleCode.ADMIN):
        return True, ""
    if role == RoleCode.ANALYST:
        return False, "内部员工不能访问单个客户"
    if role in (RoleCode.ADVISOR, RoleCode.MANAGER):
        col = FinCustomerProfile.advisor_id if role == RoleCode.ADVISOR else FinCustomerProfile.manager_id
        owner = (
            await db.execute(select(col).where(FinCustomerProfile.customer_id == customer_id))
        ).scalar_one_or_none()
        return (owner is not None and owner == principal.user_id), "不是本人名下的客户"
    return False, "岗位无法识别"


async def _authorize(
    principal: Principal, action: str, resource: Any, via_agent: str | None, db: AsyncSession
) -> None:
    # 第 1 步：角色级
    codes = await get_permission_codes(principal.user_id, db)
    if action not in codes:
        _deny(principal, action, resource, via_agent, "role", "角色没有该权限码")

    # 第 2 步：Agent 能力上限
    if via_agent is not None:
        caps = AGENT_CAPABILITIES.get(via_agent)
        if caps is None:
            _deny(principal, action, resource, via_agent, "agent", "未登记的 Agent")
        elif action not in caps:
            _deny(principal, action, resource, via_agent, "agent", "超出 Agent 能力上限")

    # 第 3 步：对象级
    if resource is None:
        return
    if isinstance(resource, CustomerResource):
        allowed, reason = await _in_customer_scope(principal, resource.customer_id, db)
        if not allowed:
            _deny(principal, action, resource, via_agent, "object", reason)
        return
    # 不认识的对象类型：失败即关闭
    _deny(principal, action, resource, via_agent, "object", "不支持的授权对象")


async def authorize(
    principal: Principal,
    action: str,
    resource: Any = None,
    via_agent: str | None = None,
    *,
    db: AsyncSession | None = None,
) -> None:
    """通过时返回 None，拒绝时抛 ForbiddenError（403）并写审计。

    db 传入当前请求的会话；不传时自建一个会话，只读。
    """
    if db is not None:
        await _authorize(principal, action, resource, via_agent, db)
        return
    async with get_sessionmaker()() as session:
        await _authorize(principal, action, resource, via_agent, session)


def require_permission(action: str):
    """路由依赖：先认证（get_principal），再做第 1 步角色级判定。对象级判定在路由或服务里做。"""

    async def _dep(principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)) -> Principal:
        await authorize(principal, action, db=db)
        return principal

    return _dep
