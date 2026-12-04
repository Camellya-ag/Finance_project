"""适当性检查接口（API 2.5 POST /api/risk/suitability-check，FR-208）。

- 权限 suitability.check（全部角色），再做对象级授权：客户只能查本人，顾问、经理只能查名下，
  风控专员、管理员全部（架构 4.2）。
- 通过：code 200，data 为结果；不通过：code 1005（HTTP 200），data 为完整结果；
  产品或客户不存在 404；矩阵缺失 500。后两种都不会返回 is_suitable=true。

产品接口（API 2.6）的路由也挂在本模块的 router 上导出（router_registry 只注册本 router）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import product
from app.core.database import get_db
from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import CustomerResource, authorize, require_permission
from app.core.security.principal import Principal
from app.service.suitability import SuitabilityResult, SuitabilityService

router = APIRouter(tags=["适当性"])

CHECK = "suitability.check"
_MAX_ID = 2**63 - 1


class SuitabilityCheckRequest(BaseModel):
    customer_id: int = Field(ge=1, le=_MAX_ID)
    product_id: int = Field(ge=1, le=_MAX_ID)


@router.post("/api/risk/suitability-check", response_model=ApiResponse[SuitabilityResult], summary="适当性检查")
async def suitability_check(
    body: SuitabilityCheckRequest,
    principal: Principal = Depends(require_permission(CHECK)),
    db: AsyncSession = Depends(get_db),
):
    await authorize(principal, CHECK, CustomerResource(body.customer_id), db=db)
    result = await SuitabilityService.ensure_suitable(body.customer_id, body.product_id, db)
    return ok(result)


router.include_router(product.router)
