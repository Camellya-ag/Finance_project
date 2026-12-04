"""交互式创建管理员，不覆盖或恢复已有账号。

在项目根目录执行 python -m scripts.init_admin；数据库表必须事先存在。
"""
import asyncio
import getpass

from sqlalchemy import select

from app.core.security.security import _plain_password_length_ok, hash_password
from app.modules.system.repository_rbac import RbacRepository
from app.core.database import engine, session_factory
from app.modules.system.models_users import User


async def create_admin(username: str, password: str) -> None:
    if not 3 <= len(username) <= 50 or not _plain_password_length_ok(password):
        raise ValueError("用户名须为 3–50 个字符，密码须为 8–16 个字符")
    if any(ord(ch) < 32 for ch in password):
        raise ValueError("密码不能包含控制字符")
    async with session_factory() as db:
        # 已软删除的同名账号也占用用户名，避免意外恢复或覆盖。
        if (await db.scalars(select(User.id).where(User.username == username))).first() is not None:
            raise ValueError("账号已存在，未修改任何数据")
        # 初始化目录和角色后绑定新用户；提交前任何失败都会随会话关闭回滚。
        await RbacRepository._ensure_permissions(db)
        await RbacRepository._ensure_builtin_roles(db)
        user = User(username=username, password_hash=await asyncio.to_thread(hash_password, password))
        db.add(user)
        await db.flush()
        await RbacRepository._bind_role_code(db, user.id, "admin")
        await db.commit()


async def _run(username: str, password: str) -> None:
    """在同一个事件循环中创建账号并释放异步数据库引擎。"""
    try:
        await create_admin(username, password)
    finally:
        await engine.dispose()


def main() -> None:
    username = input("管理员用户名: ").strip()
    password = getpass.getpass("密码: ")
    if password != getpass.getpass("确认密码: "):
        raise SystemExit("两次密码不一致")
    asyncio.run(_run(username, password))
    print("管理员创建成功")


if __name__ == "__main__":
    main()
