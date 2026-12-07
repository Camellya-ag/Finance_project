"""产品接口（API 2.6）：GET /api/product/list、GET /api/product/{id}，权限 chat.customer（全部角色）；
POST /api/product/recommend 推荐，权限 product.recommend（顾名下；风、管只读，不能据此下单）。

金额、净值、收益率、费率在响应里一律是字符串（API 1.1）。
本路由挂在 app.api.suitability.router 上导出，不单独在 router_registry 注册。
"""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.neo4j_tool import Neo4jClient, get_neo4j
from app.core.database import get_db
from app.core.responses.responses import ApiResponse, PageData, PageParams, ok
from app.core.security.policy import CustomerResource, authorize, require_permission
from app.core.security.principal import Principal
from app.model.entities import FinProduct
from app.model.schemas import BjDatetime
from app.service.product import ProductService
from app.service.recommendation import recommend

logger = logging.getLogger("app.api.product")

router = APIRouter(prefix="/api/product", tags=["产品"])

VIEW = "chat.customer"
_MAX_ID = 2**63 - 1

ProductType = Literal["货币基金", "债券基金", "混合基金", "股票基金", "银行理财", "保险产品", "信托产品", "结构性存款"]
ProductRisk = Literal["R1", "R2", "R3", "R4", "R5"]
ProductStatus = Literal["在售", "暂停", "到期", "清盘"]
Keyword = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]


class ProductOut(BaseModel):
    id: int
    product_code: str
    product_name: str
    product_type: str
    risk_level: str
    expected_return: str | None  # 百分数值，"4.5000" 表示 4.5%
    min_amount: str
    term_days: int  # 0 表示活期
    fund_manager: str | None
    nav: str | None
    nav_date: date | None
    purchase_fee_rate: str  # %
    redeem_fee_rate: str  # %
    status: str
    update_time: BjDatetime


def _s(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def product_out(p: FinProduct) -> ProductOut:
    return ProductOut(
        id=p.id,
        product_code=p.product_code,
        product_name=p.product_name,
        product_type=p.product_type,
        risk_level=p.risk_level,
        expected_return=_s(p.expected_return),
        min_amount=str(p.min_amount),
        term_days=p.term_days,
        fund_manager=p.fund_manager,
        nav=_s(p.nav),
        nav_date=p.nav_date,
        purchase_fee_rate=str(p.purchase_fee_rate),
        redeem_fee_rate=str(p.redeem_fee_rate),
        status=p.status,
        update_time=p.update_time,
    )


@router.get("/list", response_model=ApiResponse[PageData[ProductOut]], summary="产品列表")
async def list_products(
    product_type: ProductType | None = Query(None),
    risk_level: ProductRisk | None = Query(None),
    status: ProductStatus | None = Query(None),
    keyword: Keyword | None = Query(None, description="匹配产品名称、代码或基金经理"),
    page: PageParams = Depends(),
    _: Principal = Depends(require_permission(VIEW)),
    db: AsyncSession = Depends(get_db),
):
    rows, total = await ProductService(db).list_products(
        offset=page.offset,
        limit=page.page_size,
        product_type=product_type,
        risk_level=risk_level,
        status=status,
        keyword=keyword or None,
    )
    return ok(PageData[ProductOut](items=[product_out(p) for p in rows], total=total, page=page.page,
                                   page_size=page.page_size))


@router.get("/{product_id}", response_model=ApiResponse[ProductOut], summary="产品详情")
async def get_product(
    product_id: int = Path(..., ge=1, le=_MAX_ID),
    _: Principal = Depends(require_permission(VIEW)),
    db: AsyncSession = Depends(get_db),
):
    return ok(product_out(await ProductService(db).get_product(product_id)))


# ---------------------------------------------------------------------------
# 推荐（API 2.6，FR-405、FR-406、FR-209）
# ---------------------------------------------------------------------------
class RecommendIn(BaseModel):
    customer_id: int = Field(ge=1)
    count: int | None = Field(default=None, ge=1, le=10)  # 不传按 weights.yaml 的默认 3 款


def _neo4j_or_none() -> Neo4jClient | None:
    """与投顾对话同一来源（get_neo4j 进程内单例，图谱工具层会用它兜底）。
    客户端构造失败时传 None，推荐服务降级为不评估行业分散度，不报 500。"""
    try:
        return get_neo4j()
    except Exception:  # noqa: BLE001 - 图库配置异常按降级处理，不能 500
        logger.warning("Neo4j 客户端不可用，推荐将降级（不评估行业分散度）")
        return None


@router.post("/recommend", response_model=ApiResponse[dict], summary="产品推荐（顾名下；风、管只读）")
async def recommend_products(
    body: RecommendIn,
    principal: Principal = Depends(require_permission("product.recommend")),
    db: AsyncSession = Depends(get_db),
):
    """授权顺序：require_permission 角色级 → authorize 对象级（顾问限名下客户，风控专员、管理员全部）。
    风评过期或缺失时 recommend 抛的 1005 原样返回，data.reason_code 说明原因（FR-209）。"""
    await authorize(principal, "product.recommend", CustomerResource(body.customer_id), db=db)
    result = await recommend(db, body.customer_id, body.count, client=_neo4j_or_none())
    return ok(result.to_dict())
