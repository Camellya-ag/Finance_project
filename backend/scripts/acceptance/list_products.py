"""只读列出在售产品，供验收测试选品。"""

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
                    "SELECT id, product_name, risk_level, min_amount, status "
                    "FROM fin_product ORDER BY risk_level, id"
                )
            )
        ).all()
        for row in rows:
            print(f"id={row.id} {row.product_name} {row.risk_level} 起投={row.min_amount} {row.status}")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
