"""插入演示客户「阿通」及客户角色，不创建画像（用于从风险测评问卷开始的完整流程测试）。"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.database.session import get_engine, get_sessionmaker  # noqa: E402
from app.core.security.security import hash_password  # noqa: E402
from app.model.entities import SysRole, SysUser, SysUserRole  # noqa: E402


async def main() -> None:
    if get_settings().APP_RW_USER != "app_rw":
        raise RuntimeError("必须使用 app_rw")
    today = date.today()
    async with get_sessionmaker()() as db:
        role = (await db.execute(select(SysRole).where(SysRole.code == "customer"))).scalar_one()
        user = (await db.execute(select(SysUser).where(SysUser.username == "atong"))).scalar_one_or_none()
        if user is None:
            user = SysUser(
                username="atong", real_name="阿通", gender="男", birth_date=date(1995, 3, 20),
                customer_level="普通", open_date=today, user_type="CUSTOMER",
                password_hash=hash_password("Test@1234"),
            )
            db.add(user)
            await db.flush()
            db.add(SysUserRole(user_id=user.id, role_id=role.id))
        else:
            if user.user_type != "CUSTOMER" or user.real_name != "阿通":
                raise RuntimeError(f"已有账号与预期不符：atong（id={user.id}）")
        await db.commit()
        print(f"atong customer_id={user.id}")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
