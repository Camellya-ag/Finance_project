# 导入用途说明
# fastapi.Depends：工厂函数用它取得本次请求的数据库会话。
# sqlalchemy.ext.asyncio.AsyncSession：标注这一次请求绑定的会话。
# core.errors.BusinessError：注册时用户名已被占用就抛出。
# core.security.hash_password、verify_password：在线程中计算和校验密码哈希。
# dao.users_dao.UserRepository：按用户名或主键读用户，并写入新用户。
# database.get_db：提供请求级会话。接口不直接依赖它，由本文件的工厂函数取得。
# model.users.User：标注核对或注册得到的用户对象。
# service.transactions.commit：注册成功后提交事务；提交失败会先回滚再抛出。

"""登录核对与注册。cookie 和 token 仍由接口处理。

Service 只核对用户是否可登录、用户名能否注册，并在注册成功后提交事务。
DAO 只做读写。密码哈希通过受限线程池执行，本层不签发令牌。
"""

from fastapi import Depends
import anyio
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.core.exceptions.errors import BusinessError
from app.core.security.security import hash_password, verify_password
from app.modules.system.repository_users import UserRepository
from app.core.database import get_db
from app.modules.system.models_users import User
from app.core.database.transactions import commit

# 限制同时执行的密码哈希任务数，避免计算密集型操作占住事件循环。
_password_limiter = anyio.CapacityLimiter(4)


class AuthService:
    """登录和注册的业务入口。一个实例只用这一次请求的会话。令牌和 cookie 不在这里处理。"""

    def __init__(self, db: AsyncSession):
        """记下本次请求的会话，后面的方法都通过它访问数据库。"""
        self.db = db

    async def authenticate(self, username: str, plain_password: str) -> User | None:
        """核对用户名和密码。只查未删除用户（is_deleted==1）。

        用户不存在或密码不对，都返回 None，不说明是哪一种。
        比对在线程中完成，通过后不在这里写库、也不提交。
        """
        user = await UserRepository.get_by_username(self.db, username)
        # bcrypt 是同步计算，交给受限线程池以避免阻塞事件循环。
        if user is None or not await anyio.to_thread.run_sync(verify_password, plain_password, user.password_hash, limiter=_password_limiter):
            return None
        return user

    async def register(self, username: str, plain_password: str) -> User:
        """注册用户。用户名已存在则拒绝，含已逻辑删除的同名用户。

        密码哈希在线程中算好，再交给 DAO 写入。成功后提交事务。
        """
        # 不区分是否已删除：同名记录还在库里就不能再注册。
        if await UserRepository.username_exists(self.db, username):
            raise BusinessError("用户名已存在", status_code=409)
        # 在受限线程池执行同步哈希。
        password_hash = await anyio.to_thread.run_sync(hash_password, plain_password, limiter=_password_limiter)
        try:
            user = await UserRepository.create_user(self.db, username, password_hash)
            await commit(self.db)
        except IntegrityError as exc:
            await self.db.rollback()
            # 数据库唯一约束兜底处理并发注册；仅将 MySQL 重复键转换为 409。
            if exc.orig.args and exc.orig.args[0] == 1062:
                raise BusinessError("用户名已存在", status_code=409) from exc
            raise
        return user

    async def get_active_user(self, user_id: int) -> User | None:
        """按主键取未删除用户（is_deleted==1）。只读，不提交事务。没有则返回 None。"""
        return await UserRepository.get_by_id(self.db, user_id)


def auth_service(db: AsyncSession = Depends(get_db)) -> AuthService:
    """同步工厂：取出本次请求的会话，并构造 AuthService。

    函数本身不是 async，只负责组装。接口依赖本函数，不直接 Depends(get_db)。
    """
    return AuthService(db)
