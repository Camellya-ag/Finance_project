# 导入用途说明
# fastapi.Depends：工厂函数用它取得本次请求的数据库会话。
# sqlalchemy.ext.asyncio.AsyncSession：标注这一次请求绑定的会话。
# core.errors.BusinessError：角色、权限或用户不合法时抛出的业务错误。
# dao.rbac_dao.RbacRepository：角色、权限和用户绑定的查询与写入。
# database.get_db：提供请求级会话。接口不直接依赖它，由本文件的工厂函数取得。
# service.transactions.commit：写成功后提交事务；提交失败会先回滚再抛出。

"""角色、权限与用户绑定的业务规则，以及事务。

Service 负责编码是否重复、内置角色能不能删、管理员角色的权限，以及最后一名系统管理员不能被拿掉 admin。
DAO 只做读写。is_deleted==1 表示角色或用户未删除。
"""

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions.errors import BusinessError
from app.modules.system.repository_rbac import RbacRepository
from app.core.database import get_db
from app.core.database.transactions import commit


class RbacService:
    """权限业务入口。一个实例只用这一次请求的会话；规则在方法里，读写交给 RbacRepository。"""

    def __init__(self, db: AsyncSession):
        """记下本次请求的会话，后面的方法都通过它访问数据库。"""
        self.db = db

    async def role_codes(self, user_id: int) -> list[str]:
        """返回这名用户当前的角色编码。只读，不提交事务。"""
        return await RbacRepository.role_codes(self.db, user_id)

    async def permission_codes(self, user_id: int) -> set[str]:
        """返回这名用户通过角色得到的权限编码。只读，不提交事务。"""
        return await RbacRepository.permission_codes(self.db, user_id)

    async def list_users(self, page: int, size: int):
        """分页列出用户，并为每个用户附上他的角色。只读，不提交事务。"""
        users, total = await RbacRepository.list_users(self.db, page, size)
        pairs = []
        for user in users:
            pairs.append((user, await RbacRepository.roles_of_user(self.db, user.id)))
        return pairs, total

    async def list_role_options(self):
        """列出供选择的角色。只读，不提交事务。"""
        return await RbacRepository.list_role_options(self.db)

    async def list_roles(self, page: int, size: int):
        """分页列出角色，并为每个角色附上它的权限。只读，不提交事务。"""
        roles, total = await RbacRepository.list_roles(self.db, page, size)
        pairs = []
        for role in roles:
            pairs.append((role, await RbacRepository.permissions_of_role(self.db, role.id)))
        return pairs, total

    async def list_permissions(self):
        """列出全部权限。只读，不提交事务。"""
        return await RbacRepository.list_permissions(self.db)

    async def _require_role(self, role_id: int):
        """取出未删除的角色。is_deleted==1 才算还在；没有则抛出不存在。"""
        role = await RbacRepository.get_alive_role(self.db, role_id)
        if role is None:
            raise BusinessError("角色不存在", status_code=404)
        return role

    async def create_role(self, code: str, name: str):
        """新建角色。编码已存在则拒绝，含已逻辑删除的同编码角色。名称会去掉首尾空白。

        新角色还没有权限，返回时第二项是空列表。写入成功后提交事务。
        """
        # 编码只要出现过就占用，不因为角色已逻辑删除而放开。
        if await RbacRepository.role_code_exists(self.db, code):
            raise BusinessError("角色编码已存在", status_code=409)
        role = await RbacRepository.create_role(self.db, code, name.strip())
        await commit(self.db)
        return role, []

    async def update_role_name(self, role_id: int, name: str):
        """修改未删除角色的名称，去掉首尾空白后写入。成功后提交，并返回角色和它现有的权限。"""
        role = await self._require_role(role_id)
        await RbacRepository.update_role_name(self.db, role, name.strip())
        await commit(self.db)
        return role, await RbacRepository.permissions_of_role(self.db, role.id)

    async def delete_role(self, role_id: int) -> None:
        """逻辑删除角色。DAO 把 is_deleted 写成 0；1 表示未删除。

        内置角色不能删。还有未删除用户绑着这个角色时也不能删。通过后提交事务。
        """
        role = await self._require_role(role_id)
        # 内置角色只保留在系统里，不允许从这里删掉。
        if role.is_builtin == 1:
            raise BusinessError("内置角色不可删除", status_code=400)
        if await RbacRepository.role_has_active_users(self.db, role.id):
            raise BusinessError("仍有用户绑定该角色", status_code=400)
        await RbacRepository.delete_role(self.db, role)
        await commit(self.db)

    async def replace_role_permissions(self, role_id: int, permission_ids: list[int]):
        """用一份新的权限列表替换角色现有权限。角色必须未删除。成功后提交事务。

        admin 角色不采用调用方的列表，而是绑上当前全部权限。
        其他角色会先去掉重复编号；有任何一个编号不存在就拒绝。
        """
        role = await self._require_role(role_id)
        if role.code == "admin":
            # 系统管理员角色始终拥有全部权限，忽略这次传来的权限编号。
            permission_ids = await RbacRepository.all_permission_ids(self.db)
        else:
            # 去掉重复编号，并保留第一次出现的顺序。
            permission_ids = list(dict.fromkeys(permission_ids))
            if permission_ids and not await RbacRepository.permission_ids_exist(self.db, permission_ids):
                raise BusinessError("包含不存在的权限", status_code=422)
        await RbacRepository.replace_role_permissions(self.db, role, permission_ids)
        await commit(self.db)
        return role, await RbacRepository.permissions_of_role(self.db, role.id)

    async def replace_user_roles(self, user_id: int, role_ids: list[int]):
        """用一份新的角色列表替换用户现有角色。用户和角色都必须未删除。成功后提交事务。

        空列表表示清空角色。最后一个系统管理员不能被拿掉 admin 角色。
        """
        user = await RbacRepository.get_user(self.db, user_id)
        if user is None:
            raise BusinessError("用户不存在", status_code=404)
        # 去掉重复的角色编号，并保留第一次出现的顺序。
        role_ids = list(dict.fromkeys(role_ids))
        # 空列表就是清空。有编号时，每个都必须能查到未删除角色（is_deleted==1）。
        roles = await RbacRepository.get_alive_roles_by_ids(self.db, role_ids) if role_ids else []
        if role_ids and {role.id for role in roles} != set(role_ids):
            raise BusinessError("包含无效角色", status_code=422)
        admin = await RbacRepository.get_admin_role(self.db)
        current_codes = set(await RbacRepository.role_codes(self.db, user.id))
        next_codes = {role.code for role in roles}
        # 这次会拿掉 admin。除本人外已经没有其他未删除的系统管理员时，拒绝。
        if admin is not None and "admin" in current_codes and "admin" not in next_codes:
            others = await RbacRepository.alive_admin_user_count(self.db, exclude_user_id=user.id)
            if others == 0:
                raise BusinessError("至少保留一个系统管理员", status_code=400)
        await RbacRepository.replace_user_roles(self.db, user, roles)
        await commit(self.db)
        return user, await RbacRepository.roles_of_user(self.db, user.id)


def rbac_service(db: AsyncSession = Depends(get_db)) -> RbacService:
    """同步工厂：取出本次请求的会话，并构造 RbacService。

    函数本身不是 async，只负责组装。接口依赖本函数，不直接 Depends(get_db)。
    """
    return RbacService(db)
