"""可选客户列表接口（API 2.5"可选客户列表"，2026-12-07 加）。

`GET /api/customer/list?keyword=&page=&page_size=`，给画像、图谱、风评、投顾等页面的客户下拉框用。

可见范围只认 Token，与 `policy._in_customer_scope`、NL2SQL `resolve_row_scope` 同一套规则：
- 理财顾问 = fin_customer_profile.advisor_id 为本人；客户经理 = manager_id 为本人。
  归属判定依赖画像行，所以没有画像的客户对顾问和经理不可见（与 _in_customer_scope 的
  "没有画像的客户对顾问和经理一律拒绝"一致）。
- 风控专员、管理员 = 全部状态正常的客户，含还没有画像的（has_profile=false）。
- 客户本人、内部员工（OQ-38 只能看汇总）以及不认识的岗位一律 403（失败即关闭）。

返回字段收敛到下拉框所需：客户编号、全名（员工看全名，API 1.5）、手机号后 4 位、
风险等级代码、是否有画像。不返回证件号、完整手机号、银行卡。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenError
from app.core.responses.responses import ApiResponse, PageData
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.model.entities import FinCustomerProfile, SysUser
from app.model.enums import USER_STATUS_ACTIVE, RoleCode

router = APIRouter(tags=["可选客户列表"])

# LIKE 转义：把用户输入里的 \、%、_ 都当字面量（不当通配符）
_LIKE_ESCAPES = {"\\": "\\\\", "%": "\\%", "_": "\\_"}


def _escape_like(keyword: str) -> str:
    for ch, esc in _LIKE_ESCAPES.items():
        keyword = keyword.replace(ch, esc)
    return keyword


@router.get("/api/customer/list", response_model=ApiResponse[PageData[dict]], summary="可选客户列表")
async def list_customers(
    keyword: str | None = Query(None, max_length=64, description="按姓名或手机尾号模糊匹配"),
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    page_size: int = Query(20, ge=1, le=50, description="每页条数，默认 20、最大 50"),
    principal: Principal = Depends(require_permission("profile.view")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[PageData[dict]]:
    role = principal.role
    if role in (RoleCode.CUSTOMER, RoleCode.ANALYST) or role is None:
        # 客户本人没有下拉框场景；内部员工只能查汇总统计（OQ-38），都不能看单个客户；
        # 岗位不认识时失败即关闭，与 _in_customer_scope 的兜底一致
        raise ForbiddenError("不允许执行该操作")

    conditions = [SysUser.user_type == "CUSTOMER", SysUser.status == USER_STATUS_ACTIVE]
    if role == RoleCode.ADVISOR:
        conditions.append(FinCustomerProfile.advisor_id == principal.user_id)
    elif role == RoleCode.MANAGER:
        conditions.append(FinCustomerProfile.manager_id == principal.user_id)
    # 风控专员、管理员不加归属条件 = 全部客户

    base = (
        select(
            SysUser.id,
            SysUser.real_name,
            SysUser.phone,
            FinCustomerProfile.risk_level_code,
            FinCustomerProfile.id.label("profile_id"),
        )
        .outerjoin(FinCustomerProfile, FinCustomerProfile.customer_id == SysUser.id)
        .where(*conditions)
    )
    if keyword and keyword.strip():
        # 参数化模糊匹配：姓名，或手机尾号（手机号后 4 位里含 keyword），通配符已转义为字面量
        kw = f"%{_escape_like(keyword.strip())}%"
        base = base.where(
            (SysUser.real_name.like(kw, escape="\\")) | (func.right(SysUser.phone, 4).like(kw, escape="\\"))
        )

    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = (
        (
            await db.execute(
                base.order_by(SysUser.real_name, SysUser.id).offset((page - 1) * page_size).limit(page_size)
            )
        )
        .all()
    )

    items = [
        {
            "customer_id": row.id,
            "name": row.real_name,
            "phone_tail": (row.phone or "")[-4:] if row.phone else "",
            "risk_level_code": row.risk_level_code,
            "has_profile": row.profile_id is not None,
        }
        for row in rows
    ]
    return ApiResponse(data=PageData(items=items, total=total, page=page, page_size=page_size))
