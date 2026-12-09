"""只读核对：阿通名下预警明细（验证可疑意图三连问是否触发 suspicious_intent）。"""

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
                    "SELECT id, alert_no, alert_source, alert_type, alert_level, status, create_time "
                    "FROM fin_risk_alert WHERE customer_id = 290425 ORDER BY id DESC LIMIT 6"
                )
            )
        ).all()
        print("阿通预警:")
        for row in rows:
            print(f"  {row.alert_no} 来源={row.alert_source} 类型={row.alert_type} 级别={row.alert_level} {row.status} {row.create_time}")
        if not rows:
            print("  （无）")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
