# 导入用途说明
# sqlalchemy.Integer、String：定义主键、内置标记和短文本列。
# sqlalchemy.UniqueConstraint：用户与角色、角色与权限关联表的组合唯一，防止重复绑定。
# sqlalchemy.orm.Mapped、mapped_column：标注列的 Python 类型并声明数据库列。
# 关联只保存整型编号，不建数据库物理外键；本模块不导入 relationship，绑定关系由 DAO 显式查询。
# database.Base：继承逻辑删除与时间字段，并把这些表登记到同一 MetaData。

"""系统角色与权限。关联表只存编号，不建物理外键。"""

from sqlalchemy import Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Role(Base):
    """角色表。用户通过 sys_users_roles 获得角色，角色通过 sys_roles_permissions 获得权限。

    不声明 relationship。角色能否删除由业务层判断，数据库不做级联。
    """

    # 继承 Base 的公共字段：
    # is_deleted：逻辑删除标记，1 表示未删除，0 表示已删除。
    # created_at：创建时间。
    # updated_at：更新时间。
    __tablename__ = "sys_roles"  # 角色表。
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)  # 角色主键，自增。
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)  # 程序使用的角色编码，全局唯一。
    name: Mapped[str] = mapped_column(String(50), nullable=False)  # 界面展示名称，不要求唯一。
    # 1 表示系统内置，不允许当普通角色删除；0 表示后来新增的角色。
    # ORM 未传时用 default，直接执行 SQL 且未传时用 server_default。
    is_builtin: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class Permission(Base):
    """权限表。一行一个权限码，与路由目录中的编码对应。

    不声明 relationship。哪些角色拥有该权限记在 sys_roles_permissions。
    """

    # 继承 Base 的公共字段：
    # is_deleted：逻辑删除标记，1 表示未删除，0 表示已删除。
    # created_at：创建时间。
    # updated_at：更新时间。
    __tablename__ = "sys_permissions"  # 权限表。
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)  # 权限主键，自增。
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)  # 权限码，全局唯一；路由校验比对的是这个值。
    name: Mapped[str] = mapped_column(String(50), nullable=False)  # 界面展示名称。
    module: Mapped[str] = mapped_column(String(50), nullable=False)  # 功能模块名，供权限列表分组，不参与鉴权比较。


class UserRole(Base):
    """用户与角色的多对多关联。同一用户不能重复绑定同一角色。

    user_id、role_id 只存编号，不建物理外键：删除用户或角色时不由数据库级联改写本表，
    编号是否仍指向未删除记录由业务层校验。不声明 relationship。
    """

    # 继承 Base 的公共字段：
    # is_deleted：逻辑删除标记，1 表示未删除，0 表示已删除。
    # created_at：创建时间。
    # updated_at：更新时间。
    __tablename__ = "sys_users_roles"  # 用户与角色的关联表。
    # 组合唯一：同一对用户和角色只有一行。约束名固定，便于对照库表。
    __table_args__ = (UniqueConstraint("user_id", "role_id", name="uq_sys_users_roles"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)  # 关联行主键，自增。
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)  # 用户编号。只建索引，不建物理外键。
    role_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)  # 角色编号。只建索引，不建物理外键。


class RolePermission(Base):
    """角色与权限的多对多关联。同一角色不能重复授予同一权限。

    role_id、permission_id 只存编号，不建物理外键，不声明 relationship。
    权限是否存在、角色是否允许改授权，由业务层在分配时检查。
    """

    # 继承 Base 的公共字段：
    # is_deleted：逻辑删除标记，1 表示未删除，0 表示已删除。
    # created_at：创建时间。
    # updated_at：更新时间。
    __tablename__ = "sys_roles_permissions"  # 角色与权限的关联表。
    # 组合唯一：同一角色对同一权限只有一行。
    __table_args__ = (UniqueConstraint("role_id", "permission_id", name="uq_sys_roles_permissions"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)  # 关联行主键，自增。
    role_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)  # 角色编号。只建索引，不建物理外键。
    permission_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)  # 权限编号。只建索引，不建物理外键。
