"""风控测试的公共夹具。规则、分级测试不连库；引擎、接口测试的写入都在回滚的事务里，Redis 只用 15 号库。

- ready / events / headers：沿用业务操作测试的夹具（两位 C3 客户、R2 产品、系统账号；事件记录器；登录头）。
- pending_clean：测试前后删掉 15 号库的 risk:alert:pending。
- add_txn：直接插一条流水（默认业务操作来源、未监测、当前时间的转出）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

import pytest

from app.core.database import get_redis
from app.model.entities import FinTransaction
from app.service.risk_engine import PENDING_KEY, now_bj
from tests.operation.conftest import events, headers, ready  # noqa: F401  复用夹具


@pytest.fixture
async def pending_clean():
    r = get_redis()
    await r.delete(PENDING_KEY)
    yield r
    await r.delete(PENDING_KEY)


@pytest.fixture
def add_txn(db_session, ready):  # noqa: F811
    async def _add(
        customer: str = "cust1",
        *,
        kind: str = "转出",
        amount: str | None = "1000",
        at: datetime | None = None,
        **kw,
    ) -> FinTransaction:
        if kind in ("转入", "转出"):
            fields = {"transaction_type": "转账", "direction": kind, "counterparty_account": "6222000011112222"}
            fields["status"] = "已确认"
        else:
            fields = {"transaction_type": kind, "product_id": ready.product.id, "status": "待确认"}
        fields.update(kw)
        txn = FinTransaction(
            transaction_no=f"TR{uuid.uuid4().hex[:20]}",
            customer_id=ready.cid(customer),
            amount=None if amount is None else Decimal(amount),
            fund_channel=fields.pop("fund_channel", "账户"),
            source=fields.pop("source", "业务操作"),
            trade_time=at or now_bj(),
            **fields,
        )
        db_session.add(txn)
        await db_session.flush()
        return txn

    return _add
