"""只读核对：超额赎回执行后的持仓与预警终态。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text  # noqa: E402

from app.core.database.session import get_engine, get_sessionmaker  # noqa: E402


async def main() -> None:
    async with get_sessionmaker()() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT product_id, shares, frozen_shares, cost_amount, status "
                    "FROM fin_holdings WHERE customer_id = 290425"
                )
            )
        ).all()
        print("持仓:")
        for row in rows:
            print(f"  product={row.product_id} 份额={row.shares} 冻结={row.frozen_shares} 成本={row.cost_amount} {row.status}")

        rows = (
            await db.execute(
                text(
                    "SELECT transaction_no, transaction_type, amount, shares, status "
                    "FROM fin_transaction WHERE customer_id = 290425 AND transaction_type = '赎回' ORDER BY id DESC LIMIT 3"
                )
            )
        ).all()
        print("赎回流水:")
        for row in rows:
            print(f"  {row.transaction_no} {row.shares}份 {row.status}")

        rows = (
            await db.execute(
                text(
                    "SELECT alert_no, alert_source, alert_type, alert_level, status, create_time "
                    "FROM fin_risk_alert WHERE customer_id = 290425 ORDER BY id DESC LIMIT 5"
                )
            )
        ).all()
        print("预警:")
        for row in rows:
            print(f"  {row.alert_no} {row.alert_source} {row.alert_type} {row.alert_level} {row.status} {row.create_time}")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
