"""客户画像与风评接口（API 2.5，D3）。

路径：/api/profile/*，以及 /api/risk/questionnaire、/api/risk/assessment（别名，OQ-07）。
对象级范围：客户仅本人，理财顾问/客户经理限名下客户（advisor_id / manager_id），
风控专员与管理员为全部客户（API 三、架构 4.2）——对象级判定统一走 authorize + CustomerResource。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import CustomerResource, authorize, get_permission_codes, require_permission
from app.core.security.principal import Principal
from app.model.entities import FinCustomerProfile, SysUser
from app.model.enums import RoleCode
from app.service import assessment as assessment_svc
from app.service import profile as profile_svc

router = APIRouter(tags=["客户画像与风评"])


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------
class ProfileFields(BaseModel):
    """可写入画像的字段（UPDATABLE_FIELDS 的子集，金额可传数字或字符串，响应一律字符串）。"""

    investment_experience: Literal["0-1年", "1-3年", "3-5年", "5-10年", "10年以上"] | None = None
    occupation: str | None = Field(default=None, max_length=64)
    annual_income_range: str | None = Field(default=None, max_length=32)
    annual_income: Decimal | None = Field(default=None, ge=0)
    total_assets: Decimal | None = Field(default=None, ge=0)
    asset_allocation: dict[str, Any] | None = None
    product_preference: dict[str, Any] | None = None


class ProfileCreateIn(BaseModel):
    customer_id: int
    fields: ProfileFields | None = None
    dialogue_text: str | None = Field(default=None, max_length=20000)


class TagIn(BaseModel):
    tag: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=255)
    source: Literal["风评问卷", "AI对话提取", "用户自述", "默认值"]
    evidence: str = Field(default="", max_length=500)


class ProfileUpdateIn(BaseModel):
    fields: ProfileFields | None = None
    tags: list[TagIn] | None = None
    dialogue_text: str | None = Field(default=None, max_length=20000)


class AnswerIn(BaseModel):
    q: int
    a: str


class AssessmentSubmitIn(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    questionnaire_version: str = Field(min_length=1, max_length=16)
    answers: list[AnswerIn]


class AssessmentSubmitAliasIn(AssessmentSubmitIn):
    """POST /api/risk/assessment 的别名请求体：客户编号放在请求体里（OQ-07）。"""

    customer_id: int


# ---------------------------------------------------------------------------
# 问卷
# ---------------------------------------------------------------------------
@router.get("/api/risk/questionnaire", response_model=ApiResponse[dict], summary="风评问卷 16 题")
async def get_questionnaire(
    principal: Principal = Depends(require_permission("chat.customer")),
) -> ApiResponse[dict]:
    """返回题目与选项，不返回分值（API 2.5，FR-206）。全员可读。"""
    return ok(assessment_svc.questionnaire_public())


# ---------------------------------------------------------------------------
# 提交风评
# ---------------------------------------------------------------------------
async def _submit(
    customer_id: int,
    body: AssessmentSubmitIn,
    principal: Principal,
    db: AsyncSession,
) -> ApiResponse[dict]:
    await authorize(principal, "assessment.submit", CustomerResource(customer_id), db=db)
    data = await assessment_svc.submit_assessment(
        db,
        principal,
        customer_id=customer_id,
        request_id=body.request_id,
        questionnaire_version=body.questionnaire_version,
        answers=[a.model_dump() for a in body.answers],
    )
    return ok(data)


@router.post("/api/profile/{customer_id}/assessment", response_model=ApiResponse[dict], summary="提交风评")
async def submit_assessment(
    body: AssessmentSubmitIn,
    customer_id: int = Path(ge=1),
    principal: Principal = Depends(require_permission("assessment.submit")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    return await _submit(customer_id, body, principal, db)


@router.post("/api/risk/assessment", response_model=ApiResponse[dict], summary="提交风评（别名，OQ-07）")
async def submit_assessment_alias(
    body: AssessmentSubmitAliasIn,
    principal: Principal = Depends(require_permission("assessment.submit")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    return await _submit(body.customer_id, body, principal, db)


@router.get(
    "/api/profile/{customer_id}/assessment/history",
    response_model=ApiResponse[list[dict]],
    summary="风评历史",
)
async def get_assessment_history(
    customer_id: int = Path(ge=1),
    principal: Principal = Depends(require_permission("assessment.view")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[dict]]:
    await authorize(principal, "assessment.view", CustomerResource(customer_id), db=db)
    return ok(await assessment_svc.assessment_history(db, customer_id))


# ---------------------------------------------------------------------------
# 画像增删改查
# ---------------------------------------------------------------------------
@router.post("/api/profile/create", response_model=ApiResponse[dict], summary="创建画像")
async def create_profile(
    body: ProfileCreateIn,
    principal: Principal = Depends(require_permission("profile.edit")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """理财顾问创建名下客户的画像。创建时还没有画像行，对象级归属由
    advisor_id = 操作顾问本人保证（见 service/profile.py 模块说明），故只做角色级判定。"""
    data = await profile_svc.create_profile(
        db,
        principal,
        customer_id=body.customer_id,
        fields=body.fields.model_dump(exclude_unset=True) if body.fields else {},
        dialogue_text=body.dialogue_text,
    )
    return ok(data)


@router.get("/api/profile/{customer_id}", response_model=ApiResponse[dict], summary="查询画像（Cache-Aside）")
async def get_profile(
    customer_id: int = Path(ge=1),
    principal: Principal = Depends(require_permission("profile.view")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    if principal.role in (RoleCode.ADVISOR, RoleCode.MANAGER):
        if "profile.edit" in await get_permission_codes(principal.user_id, db):
            profile_id = await db.scalar(
                select(FinCustomerProfile.id).where(FinCustomerProfile.customer_id == customer_id)
            )
            if profile_id is None:
                # 创建接口允许有编辑权限的员工给无画像客户建档；有画像时仍按归属授权。
                customer = await db.get(SysUser, customer_id)
                if customer is None or customer.user_type != "CUSTOMER":
                    raise NotFoundError("客户不存在")
                raise NotFoundError("该客户还没有画像，请先创建")
    await authorize(principal, "profile.view", CustomerResource(customer_id), db=db)
    is_self = principal.is_customer and principal.role == RoleCode.CUSTOMER
    data = await profile_svc.get_profile_cached(db, customer_id, include_staff_fields=not is_self)
    return ok(data)


@router.put("/api/profile/{customer_id}", response_model=ApiResponse[dict], summary="增量更新画像")
async def update_profile(
    body: ProfileUpdateIn,
    customer_id: int = Path(ge=1),
    principal: Principal = Depends(require_permission("profile.edit")),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    await authorize(principal, "profile.edit", CustomerResource(customer_id), db=db)
    data = await profile_svc.update_profile(
        db,
        principal,
        customer_id=customer_id,
        fields=body.fields.model_dump(exclude_unset=True) if body.fields else {},
        tags=[t.model_dump() for t in body.tags] if body.tags else [],
        dialogue_text=body.dialogue_text,
    )
    return ok(data)
