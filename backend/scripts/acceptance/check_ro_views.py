"""只读核对：wealth_ro 视图数据是否与 wealth 同步（排查 NL2SQL 查不到今日数据）。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text  # noqa: E402

from app.core.database.session import get_ro_engine, get_sessionmaker  # noqa: E402


async def main() -> None:
    async with get_sessionmaker()() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT transaction_no, transaction_type, amount, status, create_time "
                    "FROM fin_transaction WHERE customer_id = 290425 ORDER BY id DESC LIMIT 5"
                )
            )
        ).all()
        print("wealth.fin_transaction（阿通）:")
        for row in rows:
            print(f"  {row.transaction_no} {row.transaction_type} {row.amount} {row.status} {row.create_time}")

    async with get_ro_engine().connect() as conn:
        try:
            rows = (
                await conn.execute(
                    text(
                        "SELECT transaction_no, transaction_type, amount, status, trade_time "
                        "FROM v_transaction WHERE customer_id = 290425 ORDER BY transaction_id DESC LIMIT 5"
                    )
                )
            ).all()
            print("wealth_ro.v_transaction（阿通）:")
            for row in rows:
                print(f"  {row.transaction_no} {row.transaction_type} {row.amount} {row.status} {row.trade_time}")
            if not rows:
                print("  （空！视图看不到今天的流水）")
        except Exception as exc:
            print(f"  视图查询失败: {exc}")

        rows = (await conn.execute(text("SELECT COUNT(*) AS c FROM v_transaction"))).all()
        print(f"  v_transaction 总行数: {rows[0].c}")
        rows = (
            await conn.execute(
                text("SELECT MAX(trade_time) AS latest FROM v_transaction")
            )
        ).all()
        print(f"  v_transaction 最新交易时间: {rows[0].latest}")
    await get_ro_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
