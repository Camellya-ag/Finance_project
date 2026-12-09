"""只读核对：阿通名下最新预警、流水、持仓、工单（验证 20 万转账的风控触发链）。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text  # noqa: E402

from app.core.database.session import get_engine, get_sessionmaker  # noqa: E402


async def main() -> None:
    async with get_sessionmaker()() as db:
        print("== 流水 ==")
        rows = (
            await db.execute(
                text(
                    "SELECT id, transaction_no, transaction_type, amount, shares, status, create_time "
                    "FROM fin_transaction WHERE customer_id = 290425 ORDER BY id DESC LIMIT 6"
                )
            )
        ).all()
        for row in rows:
            print(f"  {row.transaction_no} {row.transaction_type} 金额={row.amount} 份额={row.shares} {row.status} {row.create_time}")

        print("== 持仓 ==")
        rows = (
            await db.execute(
                text("SELECT product_id, shares, frozen_shares, cost_amount FROM fin_holdings WHERE customer_id = 290425")
            )
        ).all()
        for row in rows:
            print(f"  product_id={row.product_id} 份额={row.shares} 冻结={row.frozen_shares} 成本={row.cost_amount}")
        if not rows:
            print("  （无持仓）")

        print("== 预警 ==")
        rows = (
            await db.execute(
                text(
                    "SELECT id, alert_no, alert_level, status, trigger_rules, create_time "
                    "FROM fin_risk_alert WHERE customer_id = 290425 ORDER BY id DESC LIMIT 5"
                )
            )
        ).all()
        for row in rows:
            print(f"  {row.alert_no} 级别={row.alert_level} 状态={row.status} 命中={str(row.trigger_rules)[:150]} {row.create_time}")
        if not rows:
            print("  （无预警）")

        print("== 工单 ==")
        rows = (
            await db.execute(
                text(
                    "SELECT id, order_no, order_type, status, create_time "
                    "FROM biz_work_order WHERE customer_id = 290425 ORDER BY id DESC LIMIT 8"
                )
            )
        ).all()
        for row in rows:
            print(f"  {row.order_no} {row.order_type} {row.status} {row.create_time}")

    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
