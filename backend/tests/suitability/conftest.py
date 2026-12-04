"""适当性测试的公共夹具：在回滚的事务里造客户、画像和产品，不依赖任何种子数据。

- 日期一律相对 today_bj()（北京时间今天）计算，边界用例在任何一天都成立。
- 每个测试前后清空矩阵缓存，测"矩阵缺失"的补丁不会泄漏到其他测试。
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.model.entities import FinCustomerProfile, FinProduct, SysUser
from app.model.enums import CUSTOMER_RISK_NAMES
from app.service import suitability as suit_mod
from app.service.suitability import today_bj
from tests.conftest import _TEST_HASH

_UNSET: Any = object()


def years_ago(n: int, *, days: int = 0) -> date:
    """今天往前 n 年的同月同日，再加 days 天。2 月 29 日落到平年时取 2 月 28 日。"""
    t = today_bj()
    try:
        d = t.replace(year=t.year - n)
    except ValueError:
        d = t.replace(year=t.year - n, day=28)
    return d + timedelta(days=days)


def uid() -> str:
    return uuid.uuid4().hex[:10]


@pytest.fixture(autouse=True)
def _reset_matrix_cache():
    suit_mod.reset_matrix_cache()
    yield
    suit_mod.reset_matrix_cache()


class Factory:
    def __init__(self, db) -> None:
        self.db = db

    async def product(self, risk: str = "R3", status: str = "在售", **kw) -> FinProduct:
        code = kw.pop("product_code", f"TS{uid()}")
        p = FinProduct(
            product_code=code,
            product_name=kw.pop("product_name", f"测试产品{code}"),
            product_type=kw.pop("product_type", "混合基金"),
            risk_level=risk,
            status=status,
            **kw,
        )
        self.db.add(p)
        await self.db.flush()
        return p

    async def customer(
        self,
        level: str | None = "C3",
        *,
        birth: date | None = _UNSET,
        income: Decimal | None = Decimal("200000"),
        assets: Decimal | None = Decimal("500000"),
        valid_until: date | None = _UNSET,
        profile: bool = True,
        advisor_id: int | None = None,
        manager_id: int | None = None,
        id_card: str | None = None,
    ) -> SysUser:
        user = SysUser(
            username=f"ts_{uid()}",
            password_hash=_TEST_HASH,
            user_type="CUSTOMER",
            customer_level="普通",
            real_name="适当性测试客户",
            birth_date=years_ago(40) if birth is _UNSET else birth,
            id_card=id_card,
        )
        self.db.add(user)
        await self.db.flush()
        if profile:
            self.db.add(
                FinCustomerProfile(
                    customer_id=user.id,
                    advisor_id=advisor_id,
                    manager_id=manager_id,
                    risk_level=CUSTOMER_RISK_NAMES[level] if level else None,
                    risk_level_code=level,
                    assessment_valid_until=(today_bj() + timedelta(days=365)) if valid_until is _UNSET else valid_until,
                    annual_income=income,
                    total_assets=assets,
                )
            )
            await self.db.flush()
        return user


@pytest.fixture
def factory(db_session) -> Factory:
    return Factory(db_session)
