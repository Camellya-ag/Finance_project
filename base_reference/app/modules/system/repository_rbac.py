# 导入用途说明
# __future__.annotations：注解保留为字符串，避免运行时立刻求值类型。
# json：把用户表旧角色列里的文本解析成角色码列表。
# logging：记录迁移、种子用户和管理员兜底。
# bcrypt：创建种子用户时把口令哈希后再入库。注释不写口令。
# sqlalchemy.delete（导入名为 sql_delete）：按条件删除角色权限或用户角色关联。
# sqlalchemy.func、select、text：计数、实体查询，以及模型表达不了的原生 SQL。
# sqlalchemy.ext.asyncio.AsyncSession：标注异步会话。实体用 await scalars，多列和 text 用 await execute。
# core.rbac_catalog.PERMISSION_CATALOG：权限目录，缺的权限码在启动时补上。
# core.rbac_catalog.editor_permission_codes：编辑角色刚创建时要写入的权限码。
# model.rbac.Permission、Role、RolePermission、UserRole：权限、角色和两张关联表。
# model.users.User：系统用户。启动迁移和种子用户都写这张表。

"""角色、权限与用户绑定。启动时补齐目录、迁移 users.roles，并保证管理员可用。

本文件做数据访问，以及启动时的权限目录、内置角色和旧列迁移。
谁能改角色、能不能卸掉最后一个管理员，由 service 决定。
is_deleted==1 表示未删除，0 表示已删除。
bootstrap 在删掉用户表旧角色列之后 commit 一次；权限与内置角色收尾再 commit 一次。
没有旧列时，第一次提交会跳过，只留下末尾那一次。
管理员拥有全部权限，每次启动都重写。编辑角色只在刚创建时写入权限，已存在则不覆盖。
"""

from __future__ import annotations

import json
import logging

import bcrypt
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security.rbac_catalog import PERMISSION_CATALOG, editor_permission_codes
from app.modules.system.models_rbac import Permission, Role, RolePermission, UserRole
from app.modules.system.models_users import User

logger = logging.getLogger(__name__)

# 启动时补齐的演示账号。每项依次是用户名、明文口令、角色码。
# 口令只在创建时哈希，注释不复述。
SEED_USERS: tuple[tuple[str, str, str], ...] = (
    ("admin", "12345678", "admin"),
    ("editor", "12345678", "editor"),
    ("demo_editor", "12345678", "editor"),
    ("demo_admin", "12345678", "admin"),
)


class RbacRepository:
    """角色、权限和用户绑定的数据访问。

    请求里的提交在 service。只有 bootstrap 会在本类内部 commit，
    因为旧列迁移和权限目录初始化分步落库。启动流程不调用种子用户方法。
    """

    @staticmethod
    async def permission_codes(db: AsyncSession, user_id: int) -> set[str]:
        """返回用户当前拥有的权限码。

        连接路径是权限 ← 角色权限 ← 角色 ← 用户角色。
        只保留未删除的角色（is_deleted==1）。结果是一列多行，用 await db.execute。
        返回去重后的权限码集合，没有则是空集合。
        """
        # 权限 ← 角色权限 ← 角色 ← 用户角色。
        stmt = (
            select(Permission.code)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .join(Role, Role.id == RolePermission.role_id)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id, Role.is_deleted == 1)
        )
        # 只取一列，但按行拆包，所以走 execute，要 await。
        rows = (await db.execute(stmt)).all()
        return {code for (code,) in rows}

    @staticmethod
    async def role_codes(db: AsyncSession, user_id: int) -> list[str]:
        """返回用户未删除角色的角色码，按角色主键排序。

        连接路径是角色 ← 用户角色。用 await db.execute 取这一列。
        返回角色码列表。
        """
        stmt = (
            select(Role.code)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id, Role.is_deleted == 1)
            .order_by(Role.id)
        )
        rows = (await db.execute(stmt)).all()
        return [code for (code,) in rows]

    @staticmethod
    async def bootstrap(db: AsyncSession) -> None:
        """启动时补齐权限、内置角色并迁移旧角色数据，不自动创建或恢复用户。

        内部会 commit 两次，都要 await：
        删掉用户表上的旧角色列之后一次；权限和内置角色结束再一次。
        第一次只在旧列还在时发生。没有旧列时，权限和角色一起在末尾提交。
        管理员拥有全部权限。编辑角色只在刚创建时写入权限，已存在则不覆盖。
        无返回值。调用方是建表入口，不是普通请求。
        """
        await RbacRepository._ensure_permissions(db)
        await RbacRepository._ensure_builtin_roles(db)
        if await RbacRepository._users_roles_column_exists(db):
            await RbacRepository._migrate_json_roles(db)
            # 旧角色已经写进关联表，再删掉用户表上的旧列。text 语句用 execute，要 await。
            await db.execute(text("ALTER TABLE sys_users DROP COLUMN roles"))
            # 删列后先提交。这是 bootstrap 内部的第一次 commit，没有旧列时不会执行到这里。
            await db.commit()
            logger.info("已迁移 sys_users.roles 并删除该列")
        # 提交权限和内置角色；现有用户不在启动时创建或恢复。
        # 这是函数里的第二次 commit；没有旧列时，它是唯一的一次。
        await db.commit()

    @staticmethod
    async def bind_role_codes(db: AsyncSession, user_id: int, role_codes: list[str]) -> None:
        """按角色码依次绑定，已存在的绑定会跳过。

        不 flush、不 commit，由调用方决定何时提交。无返回值。
        """
        for code in role_codes:
            await RbacRepository._bind_role_code(db, user_id, code)

    @staticmethod
    async def list_users(db: AsyncSession, page: int, size: int) -> tuple[list[User], int]:
        """分页返回未删除的用户。

        is_deleted==1。总数单独计数，不是当前页条数。页码从 1 开始。
        实体用 await scalars，计数用 await scalar。返回（用户列表，总数）。
        """
        stmt = select(User).where(User.is_deleted == 1).order_by(User.id)
        total = await db.scalar(select(func.count()).select_from(User).where(User.is_deleted == 1))
        users = (await db.scalars(stmt.offset((page - 1) * size).limit(size))).all()
        return list(users), int(total or 0)

    @staticmethod
    async def list_role_options(db: AsyncSession) -> list[Role]:
        """返回全部未删除角色，按主键排序，供下拉使用。

        不分页。scalars 要 await。
        """
        stmt = select(Role).where(Role.is_deleted == 1).order_by(Role.id)
        return list((await db.scalars(stmt)).all())

    @staticmethod
    async def list_roles(db: AsyncSession, page: int, size: int) -> tuple[list[Role], int]:
        """分页返回未删除角色。

        总数不含已软删角色。返回（当前页，总数）。
        """
        stmt = select(Role).where(Role.is_deleted == 1).order_by(Role.id)
        total = await db.scalar(select(func.count()).select_from(Role).where(Role.is_deleted == 1))
        roles = (await db.scalars(stmt.offset((page - 1) * size).limit(size))).all()
        return list(roles), int(total or 0)

    @staticmethod
    async def list_permissions(db: AsyncSession) -> list[Permission]:
        """按主键返回权限目录中的全部权限。

        这里不按删除标记过滤。scalars 要 await。
        """
        stmt = select(Permission).order_by(Permission.id)
        return list((await db.scalars(stmt)).all())

    @staticmethod
    async def role_code_exists(db: AsyncSession, code: str) -> bool:
        """角色码是否已占用，包含已软删的角色。

        角色码唯一，软删后仍然占用，所以不看 is_deleted。返回布尔值。
        """
        stmt = select(Role.id).where(Role.code == code)
        return (await db.scalars(stmt)).first() is not None

    @staticmethod
    async def get_alive_role(db: AsyncSession, role_id: int) -> Role | None:
        """按主键取未删除的角色。

        is_deleted==1 才返回。找到返回角色，否则返回 None。
        """
        stmt = select(Role).where(Role.id == role_id, Role.is_deleted == 1)
        return (await db.scalars(stmt)).first()

    @staticmethod
    async def get_user(db: AsyncSession, user_id: int) -> User | None:
        """按主键取未删除的用户。找不到或已软删返回 None。"""
        stmt = select(User).where(User.id == user_id, User.is_deleted == 1)
        return (await db.scalars(stmt)).first()

    @staticmethod
    async def get_admin_role(db: AsyncSession) -> Role | None:
        """取未删除的管理员角色。找不到返回 None。"""
        stmt = select(Role).where(Role.code == "admin", Role.is_deleted == 1)
        return (await db.scalars(stmt)).first()

    @staticmethod
    async def get_alive_roles_by_ids(db: AsyncSession, role_ids: list[int]) -> list[Role]:
        """按主键批量取未删除的角色。

        传入编号里已软删或不存在的不会出现在结果中。返回角色列表。
        """
        stmt = select(Role).where(Role.id.in_(role_ids), Role.is_deleted == 1)
        return list((await db.scalars(stmt)).all())

    @staticmethod
    async def roles_of_user(db: AsyncSession, user_id: int) -> list[Role]:
        """返回用户当前未删除的角色实体。委托给内部查询。"""
        return await RbacRepository._roles_of_user(db, user_id)

    @staticmethod
    async def permissions_of_role(db: AsyncSession, role_id: int) -> list[Permission]:
        """返回角色已绑定的权限实体。委托给内部查询。"""
        return await RbacRepository._permissions_of_role(db, role_id)

    @staticmethod
    async def alive_admin_user_count(db: AsyncSession, exclude_user_id: int | None = None) -> int:
        """未删除的管理员人数。exclude_user_id 有值时把该用户排除。

        service 用排除后的人数判断会不会卸掉最后一个管理员。返回整数。
        """
        return await RbacRepository._alive_admin_user_count(db, exclude_user_id)

    @staticmethod
    async def all_permission_ids(db: AsyncSession) -> list[int]:
        """返回全部权限主键。

        多行单列用 await execute。不按删除标记过滤。
        """
        rows = (await db.execute(select(Permission.id))).all()
        return [row.id for row in rows]

    @staticmethod
    async def permission_ids_exist(db: AsyncSession, permission_ids: list[int]) -> bool:
        """传入的权限主键是否都存在。

        查出来的集合必须和传入集合相同。有缺失返回 False。execute 要 await。
        """
        stmt = select(Permission.id).where(Permission.id.in_(permission_ids))
        found = {row.id for row in (await db.execute(stmt)).all()}
        return found == set(permission_ids)

    @staticmethod
    async def role_has_active_users(db: AsyncSession, role_id: int) -> bool:
        """是否还有未删除的用户绑着这个角色。

        路径是用户角色 JOIN 用户，用户 is_deleted==1。有一行即返回 True。
        """
        stmt = (
            select(UserRole.id)
            .join(User, User.id == UserRole.user_id)
            .where(UserRole.role_id == role_id, User.is_deleted == 1)
        )
        return (await db.scalars(stmt)).first() is not None

    @staticmethod
    async def create_role(db: AsyncSession, code: str, name: str) -> Role:
        """插入一个非内置角色。

        add 同步。flush 和 refresh 要 await，取回主键和数据库默认值。不 commit。
        返回新角色。
        """
        role = Role(code=code, name=name, is_builtin=0)
        db.add(role)
        await db.flush()
        await db.refresh(role)
        return role

    @staticmethod
    async def update_role_name(db: AsyncSession, role: Role, name: str) -> None:
        """只改角色名称。flush 进当前事务，不 commit。"""
        role.name = name
        await db.flush()

    @staticmethod
    async def delete_role(db: AsyncSession, role: Role) -> None:
        """软删除角色，并物理删除它的权限关联。

        先 execute 删除关联行，再把角色 is_deleted 改为 0。角色行还在，编码继续占用。
        只 flush，不 commit。能否删除由 service 判断。
        """
        await db.execute(sql_delete(RolePermission).where(RolePermission.role_id == role.id))
        # 0 表示角色已删除。
        role.is_deleted = 0
        await db.flush()

    @staticmethod
    async def replace_role_permissions(db: AsyncSession, role: Role, permission_ids: list[int]) -> None:
        """用给定的权限主键整体替换角色权限。

        先删光旧关联，再逐条 add。add 同步，flush 和 refresh 要 await。不 commit。
        """
        await db.execute(sql_delete(RolePermission).where(RolePermission.role_id == role.id))
        for permission_id in permission_ids:
            db.add(RolePermission(role_id=role.id, permission_id=permission_id))
        await db.flush()
        await db.refresh(role)

    @staticmethod
    async def replace_user_roles(db: AsyncSession, user: User, roles: list[Role]) -> None:
        """用给定角色整体替换用户的角色绑定。

        先删光该用户的绑定，再逐条 add。flush 要 await。不 commit。
        """
        await db.execute(sql_delete(UserRole).where(UserRole.user_id == user.id))
        for role in roles:
            db.add(UserRole(user_id=user.id, role_id=role.id))
        await db.flush()

    @staticmethod
    async def _ensure_permissions(db: AsyncSession) -> None:
        """按权限目录补齐还没有的权限码。

        已存在的码跳过，不改名称和模块。add 同步，最后 flush。不 commit。
        """
        existing = {row.code: row for row in (await db.scalars(select(Permission))).all()}
        for code, name, module in PERMISSION_CATALOG:
            if code in existing:
                continue
            db.add(Permission(code=code, name=name, module=module))
        await db.flush()

    @staticmethod
    async def _ensure_builtin_roles(db: AsyncSession) -> None:
        """保证管理员和编辑两个内置角色存在，并处理它们的权限。

        管理员拥有当前读到的全部权限：每次都先删光再重写，避免后加的权限漏掉。
        编辑角色只在刚创建时写入权限；角色已存在则不进写入分支，不覆盖后来改过的权限。
        add 同步，flush 要 await。提交由 bootstrap 统一做。
        """
        permissions = (await db.scalars(select(Permission))).all()
        by_code = {row.code: row for row in permissions}
        admin = (await db.scalars(select(Role).where(Role.code == "admin"))).one_or_none()
        if admin is None:
            admin = Role(code="admin", name="管理员", is_builtin=1)
            db.add(admin)
            await db.flush()
        # 管理员每次启动都重写为全部权限。
        await db.execute(sql_delete(RolePermission).where(RolePermission.role_id == admin.id))
        for permission in permissions:
            db.add(RolePermission(role_id=admin.id, permission_id=permission.id))
        editor = (await db.scalars(select(Role).where(Role.code == "editor"))).one_or_none()
        if editor is None:
            editor = Role(code="editor", name="编辑", is_builtin=1)
            db.add(editor)
            await db.flush()
            # 编辑角色仅此一次写入权限。已存在的编辑角色不会走到这里。
            for code in editor_permission_codes():
                permission = by_code.get(code)
                if permission is not None:
                    db.add(RolePermission(role_id=editor.id, permission_id=permission.id))
        await db.flush()

    @staticmethod
    async def _users_roles_column_exists(db: AsyncSession) -> bool:
        """当前库的用户表是否还有旧的角色列。

        查 information_schema，确认 sys_users 是否还有旧的 roles 列。这是标量计数，用 await execute。
        计数非 0 表示列还在。
        """
        count = (
            await db.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'sys_users' AND COLUMN_NAME = 'roles'"
                )
            )
        ).scalar()
        return bool(count)

    @staticmethod
    async def _migrate_json_roles(db: AsyncSession) -> None:
        """把用户表旧角色列里的角色码绑到角色关联表。

        只处理未删除角色。认不出的角色码跳过。读旧列用 text 和 await execute。
        绑定本身不提交；删列前会 flush。
        """
        roles = (await db.scalars(select(Role).where(Role.is_deleted == 1))).all()
        roles_by_code = {role.code: role for role in roles}
        # 读出旧列。execute 要 await，结果是多列行。
        rows = (await db.execute(text("SELECT id, roles FROM sys_users"))).all()
        for user_id, raw_roles in rows:
            for code in _parse_role_codes(raw_roles):
                role = roles_by_code.get(code)
                if role is None:
                    continue
                await RbacRepository._bind_role(db, int(user_id), role.id)
        await db.flush()

    @staticmethod
    async def _ensure_seed_users(db: AsyncSession) -> list[tuple[int, str]]:
        """补齐还没有的未删除种子用户。

        同名且未删除的用户跳过。新用户的口令在这里哈希，注释不写口令。
        add 同步，flush 取回主键。返回本次新建的（用户主键，角色码），尚不绑定角色。
        """
        created: list[tuple[int, str]] = []
        for username, plain_password, role_code in SEED_USERS:
            existing = (
                await db.scalars(
                    select(User.id).where(User.username == username, User.is_deleted == 1)
                )
            ).first()
            if existing is not None:
                continue
            # 明文口令只在下一行变成哈希。
            password_hash = bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            user = User(username=username, password_hash=password_hash)
            db.add(user)
            await db.flush()
            created.append((user.id, role_code))
            logger.info("已创建种子用户 %s", username)
        return created

    @staticmethod
    async def _ensure_one_admin(db: AsyncSession) -> None:
        """保证至少有一名未删除的管理员用户。

        已经有则直接返回。否则找到管理员角色，按用户名取出账号（含已软删）。
        没有账号就新建；已软删则把 is_deleted 改回 1。然后绑定管理员角色并 flush。
        新建时的口令只在代码里哈希，注释不复述。不在这里 commit。
        """
        if await RbacRepository._alive_admin_user_count(db) > 0:
            return
        admin_role = (await db.scalars(
            select(Role).where(Role.code == "admin", Role.is_deleted == 1)
        )).one()
        # 含已软删账号，后面才有机会恢复。
        user = (await db.scalars(select(User).where(User.username == "admin"))).one_or_none()
        if user is None:
            # 口令只在下一行哈希，注释不写原文。
            password_hash = bcrypt.hashpw(b"12345678", bcrypt.gensalt()).decode("utf-8")
            user = User(username="admin", password_hash=password_hash)
            db.add(user)
            await db.flush()
            logger.info("已创建种子用户 admin")
        elif user.is_deleted != 1:
            # 恢复为未删除，保证系统里仍有管理员。
            user.is_deleted = 1
            logger.info("已恢复用户 admin，以保证系统中仍有管理员")
        await RbacRepository._bind_role(db, user.id, admin_role.id)
        await db.flush()

    @staticmethod
    async def _alive_admin_user_count(db: AsyncSession, exclude_user_id: int | None = None) -> int:
        """统计未删除用户中，绑了未删除管理员角色的人数。

        路径是用户 JOIN 用户角色 JOIN 角色，用户和角色都要 is_deleted==1。
        distinct 避免同一人多条绑定被算多次。exclude_user_id 有值时去掉这个人。
        scalar 要 await。没有则返回 0。
        """
        stmt = (
            select(func.count(func.distinct(User.id)))
            .select_from(User)
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(User.is_deleted == 1, Role.code == "admin", Role.is_deleted == 1)
        )
        if exclude_user_id is not None:
            stmt = stmt.where(User.id != exclude_user_id)
        total = await db.scalar(stmt)
        return int(total or 0)

    @staticmethod
    async def _bind_role_code(db: AsyncSession, user_id: int, role_code: str) -> None:
        """按角色码绑定一名未删除的角色。

        角色不存在或已软删时只记日志并返回。真正插入委托给 _bind_role。
        """
        role = (
            await db.scalars(select(Role).where(Role.code == role_code, Role.is_deleted == 1))
        ).one_or_none()
        if role is None:
            logger.info("跳过无法识别的角色 %s", role_code)
            return
        await RbacRepository._bind_role(db, user_id, role.id)

    @staticmethod
    async def _bind_role(db: AsyncSession, user_id: int, role_id: int) -> None:
        """若用户还没有这个角色，就加入绑定。

        已有则不动。add 同步，本方法不 flush，调用方在一批绑定后统一 flush。
        """
        exists = (
            await db.scalars(
                select(UserRole.id).where(UserRole.user_id == user_id, UserRole.role_id == role_id)
            )
        ).first()
        if exists is None:
            db.add(UserRole(user_id=user_id, role_id=role_id))

    @staticmethod
    async def _roles_of_user(db: AsyncSession, user_id: int) -> list[Role]:
        """用户绑定的未删除角色，按角色主键排序。

        路径是角色 JOIN 用户角色。实体用 await scalars。
        """
        stmt = (
            select(Role)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id, Role.is_deleted == 1)
            .order_by(Role.id)
        )
        return list((await db.scalars(stmt)).all())

    @staticmethod
    async def _permissions_of_role(db: AsyncSession, role_id: int) -> list[Permission]:
        """角色已绑定的权限，按权限主键排序。

        路径是权限 JOIN 角色权限。实体用 await scalars。
        """
        stmt = (
            select(Permission)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .where(RolePermission.role_id == role_id)
            .order_by(Permission.id)
        )
        return list((await db.scalars(stmt)).all())


def _parse_role_codes(raw) -> list[str]:
    """把旧角色列的值解析成角色码列表。

    空值返回空列表。已经是列表就逐项转成字符串。
    字节先解码成文本。文本按 JSON 解析，只有数组才采用；解析失败返回空列表。
    其他类型返回空列表。不访问数据库。
    """
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode()
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
    return []
