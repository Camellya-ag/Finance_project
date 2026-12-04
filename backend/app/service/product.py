"""产品查询（API 2.6）：列表与详情，只读。推荐接口在 D5 另做。"""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.model.entities import FinProduct


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ProductService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_products(
        self,
        *,
        offset: int,
        limit: int,
        product_type: str | None = None,
        risk_level: str | None = None,
        status: str | None = None,
        keyword: str | None = None,
    ) -> tuple[list[FinProduct], int]:
        conds = []
        if product_type:
            conds.append(FinProduct.product_type == product_type)
        if risk_level:
            conds.append(FinProduct.risk_level == risk_level)
        if status:
            conds.append(FinProduct.status == status)
        if keyword:
            pattern = f"%{_escape_like(keyword)}%"
            conds.append(
                or_(
                    FinProduct.product_name.like(pattern, escape="\\"),
                    FinProduct.product_code.like(pattern, escape="\\"),
                    FinProduct.fund_manager.like(pattern, escape="\\"),
                )
            )
        total = (await self.db.execute(select(func.count()).select_from(FinProduct).where(*conds))).scalar_one()
        rows = (
            await self.db.scalars(select(FinProduct).where(*conds).order_by(FinProduct.id).offset(offset).limit(limit))
        ).all()
        return list(rows), int(total)

    async def get_product(self, product_id: int) -> FinProduct:
        product = await self.db.get(FinProduct, product_id)
        if product is None:
            raise NotFoundError("产品不存在")
        return product
