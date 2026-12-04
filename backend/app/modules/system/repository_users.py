# 导入用途说明
# logging：创建本模块日志器。
# sqlalchemy.select：构造查询。AsyncSession 没有 query()。
# sqlalchemy.ext.asyncio.AsyncSession：标注异步会话。scalars、flush、refresh 都要 await。
# model.users.User：系统用户模型。口令列只保存调用方传入的哈希。

"""用户数据访问：按用户名或主键查询，以及插入账号。业务规则在 service。

本文件不校验口令、不签发登录凭证，也不 commit。
is_deleted==1 表示未删除，0 表示已删除。用户名有唯一约束，已软删的名字仍然占用。
"""
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.system.models_users import User

logger = logging.getLogger(__name__)


class UserRepository:
    """系统用户表的查询和插入。事务提交在 service。"""

    @staticmethod
    async def get_by_username(db: AsyncSession, username: str) -> User | None:
        """按用户名取未删除的用户。

        is_deleted==1 才返回。登录查找走这里，已软删账号视为不存在。
        实体查询用 await db.scalars。找到返回用户，否则返回 None。
        """
        stmt = select(User).where(User.username == username, User.is_deleted == 1)
        return (await db.scalars(stmt)).first()

    @staticmethod
    async def get_by_id(db: AsyncSession, user_id: int) -> User | None:
        """按主键取未删除的用户。

        已软删的行返回 None。找到返回用户，否则返回 None。
        """
        stmt = select(User).where(User.id == user_id, User.is_deleted == 1)
        return (await db.scalars(stmt)).first()

    @staticmethod
    async def username_exists(db: AsyncSession, username: str) -> bool:
        """用户名是否已被占用，包含已软删的行。

        用户名唯一，已删除账号仍然占着这个名字，所以这里不看 is_deleted。
        只查主键是否存在。返回布尔值。
        """
        stmt = select(User.id).where(User.username == username)
        return (await db.scalars(stmt)).first() is not None

    @staticmethod
    async def create_user(db: AsyncSession, username: str, password_hash: str) -> User:
        """插入用户。口令哈希由调用方算好，本方法不哈希，注释也不写口令。

        add 同步，只登记对象。flush 要 await，在当前事务里插入并取回主键。
        refresh 要 await，读回数据库默认值。不 commit。返回新用户。
        """
        user = User(username=username, password_hash=password_hash)
        db.add(user)
        await db.flush()
        await db.refresh(user)
        return user
