"""业务操作测试的公共夹具。全部写入都在回滚的事务里；Redis 只用 15 号库。

- ready：world 里两位客户的画像改成可判定（C3、风评有效、40 岁、有收入），造一个 R2 在售产品和一个 R5 产品，
  确保系统账号存在（库里没有 system 时在事务里造一个）。
- events：把 app.service.events.publish_event 换成记录器，核对发布了什么、发布了几次。
- 每个测试前后清掉 15 号库的 confirm:*、session:*:meta。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.core.database import get_redis
from app.core.security.principal import Principal, principal_from_user
from app.model.entities import FinCustomerProfile, FinHoldings, FinProduct, FinTransaction, SysUser
from app.service import events as event_bus
from app.service.suitability import reset_matrix_cache, today_bj
from tests.conftest import _TEST_HASH, login
from tests.suitability.conftest import years_ago

pytestmark = pytest.mark.db


def uid() -> str:
    return uuid.uuid4().hex[:10]


async def _clear_redis() -> None:
    r = get_redis()
    for pattern in ("confirm:*", "session:*:meta"):
        keys = [k async for k in r.scan_iter(match=pattern)]
        if keys:
            await r.delete(*keys)


@pytest.fixture(autouse=True)
async def _clean_confirm_keys():
    reset_matrix_cache()
    await _clear_redis()
    yield
    await _clear_redis()
    reset_matrix_cache()


@dataclass
class Ready:
    world: Any
    db: Any
    product: FinProduct  # R2 在售，净值 1.25，起投 1000，申购费 1.5%，赎回费 0.5%
    risky: FinProduct  # R5，C3 客户买不了
    system_user_id: int
    principals: dict[str, Principal] = field(default_factory=dict)

    def p(self, key: str) -> Principal:
        if key not in self.principals:
            self.principals[key] = principal_from_user(self.world.users[key])
        return self.principals[key]

    def cid(self, key: str) -> int:
        return self.world.users[key].id

    async def holding(self, customer_key: str, shares: str, frozen: str = "0", product: FinProduct | None = None):
        prod = product or self.product
        h = FinHoldings(
            customer_id=self.cid(customer_key),
            product_id=prod.id,
            shares=Decimal(shares),
            frozen_shares=Decimal(frozen),
            cost_amount=Decimal(shares) * Decimal(prod.nav),
            current_value=Decimal(shares) * Decimal(prod.nav),
            status="持有中",
        )
        self.db.add(h)
        await self.db.flush()
        return h

    async def get_holding(self, customer_key: str, product: FinProduct | None = None) -> FinHoldings | None:
        prod = product or self.product
        return (
            await self.db.scalars(
                select(FinHoldings)
                .where(FinHoldings.customer_id == self.cid(customer_key), FinHoldings.product_id == prod.id)
                .execution_options(populate_existing=True)
            )
        ).first()

    async def txns(self, customer_key: str) -> list[FinTransaction]:
        return list(
            (
                await self.db.scalars(
                    select(FinTransaction)
                    .where(FinTransaction.customer_id == self.cid(customer_key))
                    .order_by(FinTransaction.id)
                    .execution_options(populate_existing=True)
                )
            ).all()
        )


async def _make_ready(db, world) -> Ready:
    for key in ("cust1", "cust2"):
        user = world.users[key]
        user.birth_date = years_ago(40)
        prof = (await db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == user.id))).one()
        prof.risk_level = "平衡型"
        prof.risk_level_code = "C3"
        prof.assessment_valid_until = today_bj() + timedelta(days=200)
        prof.annual_income = Decimal("200000")
        prof.total_assets = Decimal("800000")
    code = f"OP{uid()}"
    product = FinProduct(
        product_code=code,
        product_name=f"测试稳健{code}",
        product_type="债券基金",
        risk_level="R2",
        status="在售",
        min_amount=Decimal("1000"),
        nav=Decimal("1.250000"),
        purchase_fee_rate=Decimal("1.5"),
        redeem_fee_rate=Decimal("0.5"),
    )
    risky = FinProduct(
        product_code=f"OX{uid()}",
        product_name="测试高风险",
        product_type="股票基金",
        risk_level="R5",
        status="在售",
        min_amount=Decimal("1000"),
        nav=Decimal("2.000000"),
    )
    db.add_all([product, risky])
    await db.flush()
    sys_id = await db.scalar(select(SysUser.id).where(SysUser.username == "system"))
    if sys_id is None:
        sys_user = SysUser(
            username="system",
            password_hash=_TEST_HASH,
            user_type="EMPLOYEE",
            employee_role="管理员",
            real_name="系统账号",
            status="禁用",
        )
        db.add(sys_user)
        await db.flush()
        sys_id = sys_user.id
    await db.commit()  # 只释放保存点，测试结束仍整体回滚
    return Ready(world=world, db=db, product=product, risky=risky, system_user_id=int(sys_id))


@pytest.fixture
async def ready(world, db_session, redis_clean) -> Ready:
    return await _make_ready(db_session, world)


@dataclass
class EventLog:
    items: list[tuple[str, str, Any]] = field(default_factory=list)

    def of(self, event_type: str) -> list[Any]:
        return [payload for et, _src, payload in self.items if et == event_type]


@pytest.fixture
def events(monkeypatch) -> EventLog:
    log = EventLog()

    async def _record(event_type, source_agent, payload):
        event_bus.build_envelope(event_type, source_agent, payload)  # 载荷类型不符时照样抛 TypeError
        log.items.append((event_type, source_agent, payload))
        return True

    monkeypatch.setattr(event_bus, "publish_event", _record)
    return log


@pytest.fixture
async def headers(client, ready):
    cache: dict[str, dict[str, str]] = {}

    async def get(key: str, idem: str | None = None) -> dict[str, str]:
        if key not in cache:
            cache[key] = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
        h = dict(cache[key])
        if idem is not None:
            h["Idempotency-Key"] = idem
        return h

    return get


def new_key() -> str:
    return uuid.uuid4().hex
