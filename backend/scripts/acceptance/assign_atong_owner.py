"""一次性修复：把演示客户「阿通」（290425）的画像归属到李明哲（顾问）与孙浩然（客户经理）名下。

背景：阿通先做风评，系统自动建的画像没有归属，顾问无法在名下客户列表中接手。
归属分配属于线下运营动作，系统未提供入口（需求裁剪范围），此处按开发者确认直接改两行归属列。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.database.session import get_engine, get_sessionmaker  # noqa: E402

ATONG_ID = 290425


async def main() -> None:
    if get_settings().APP_RW_USER != "app_rw":
        raise RuntimeError("必须使用 app_rw")
    async with get_sessionmaker()() as db:
        owners = (
            await db.execute(
                text("SELECT id, username FROM sys_user WHERE username IN ('advisor_li','manager_sun')")
            )
        ).all()
        ids = {row.username: row.id for row in owners}
        if set(ids) != {"advisor_li", "manager_sun"}:
            raise RuntimeError(f"归属目标账号查询异常：{owners}")
        result = await db.execute(
            text(
                "UPDATE fin_customer_profile SET advisor_id = :adv, manager_id = :mgr "
                "WHERE customer_id = :cid"
            ),
            {"adv": ids["advisor_li"], "mgr": ids["manager_sun"], "cid": ATONG_ID},
        )
        if result.rowcount != 1:
            raise RuntimeError(f"更新行数异常：{result.rowcount}")
        await db.commit()
        check = (
            await db.execute(
                text("SELECT customer_id, advisor_id, manager_id FROM fin_customer_profile WHERE customer_id = :cid"),
                {"cid": ATONG_ID},
            )
        ).one()
        print(f"已更新：customer_id={check.customer_id} advisor_id={check.advisor_id} manager_id={check.manager_id}")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
