"""只读核对阿通（290425）的风评与画像当前状态，供验收逐步确认用。"""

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
                    "SELECT id, total_score, risk_level_code, valid_until, create_time "
                    "FROM fin_risk_assessment WHERE customer_id = 290425 ORDER BY id DESC LIMIT 3"
                )
            )
        ).all()
        print("风评记录（新→旧）:")
        for row in rows:
            print(f"  id={row.id} 总分={row.total_score} 等级={row.risk_level_code} 有效期至={row.valid_until} 时间={row.create_time}")
        profile = (
            await db.execute(
                text(
                    "SELECT risk_level, risk_level_code, risk_score, judge_score, judge_level_code, "
                    "need_manual_review, assessment_valid_until, profile_version "
                    "FROM fin_customer_profile WHERE customer_id = 290425"
                )
            )
        ).one()
        print(f"画像: 正式等级={profile.risk_level}({profile.risk_level_code}) 问卷分={profile.risk_score} "
              f"研判分={profile.judge_score} 研判等级={profile.judge_level_code} "
              f"需人工审核={profile.need_manual_review} 风评有效期至={profile.assessment_valid_until} 版本={profile.profile_version}")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
