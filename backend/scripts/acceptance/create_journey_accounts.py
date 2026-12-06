"""只插入 D9 专用客户及客户角色，不创建画像。"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.database.session import get_engine, get_sessionmaker  # noqa: E402
from app.core.security.security import hash_password  # noqa: E402
from app.model.entities import SysRole, SysUser, SysUserRole  # noqa: E402


async def main() -> None:
    if get_settings().APP_RW_USER != "app_rw":
        raise RuntimeError("必须使用 app_rw")
    today = date.today()
    users = (
        ("zz_d9_journey_a", "旅程甲", "男", date(1979, 8, 15), "钻石"),
        ("zz_d9_journey_b", "旅程乙", "女", today.replace(year=today.year - 60), "普通"),
        ("zz_d9_demo_a", "演示甲", "男", date(1979, 8, 15), "钻石"),
        ("zz_d9_demo_b", "演示乙", "女", today.replace(year=today.year - 60), "普通"),
    )
    async with get_sessionmaker()() as db:
        role = (await db.execute(select(SysRole).where(SysRole.code == "customer"))).scalar_one()
        results = []
        for username, name, gender, birth, level in users:
            user = (await db.execute(select(SysUser).where(SysUser.username == username))).scalar_one_or_none()
            if user is None:
                user = SysUser(
                    username=username, real_name=name, gender=gender, birth_date=birth,
                    customer_level=level, open_date=today, user_type="CUSTOMER",
                    password_hash=hash_password("Test@1234"),
                )
                db.add(user)
                await db.flush()
                db.add(SysUserRole(user_id=user.id, role_id=role.id))
            else:
                if user.user_type != "CUSTOMER" or user.real_name != name:
                    raise RuntimeError(f"已有账号与预期不符：{username}")
            results.append((username, user.id))
        await db.commit()
        for username, customer_id in results:
            print(f"{username} customer_id={customer_id}")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
