# 导入用途说明
# sqlalchemy.Integer、String：定义主键、登录名和口令哈希列。
# sqlalchemy.orm.Mapped、mapped_column：标注列的 Python 类型并声明数据库列。
# 角色不在本表建外键，也不声明 relationship；用户与角色的对应关系记在 sys_users_roles。
# database.Base：继承逻辑删除与时间字段，并把用户表登记到同一 MetaData。

"""系统用户模型：登录账号。角色通过 sys_users_roles 关联。"""

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class User(Base):
    """登录账号表。一个登录名对应一行；角色在关联表中维护。

    不声明 relationship，读取用户时不会隐式查询角色。
    """

    # 继承 Base 的公共字段：
    # is_deleted：逻辑删除标记，1 表示未删除，0 表示已删除。登录只接受未删除账号。
    # created_at：创建时间。
    # updated_at：更新时间。
    __tablename__ = "sys_users"  # 系统用户表。
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)  # 用户主键。访问令牌的用户标识使用该编号。
    username: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)  # 登录名，全局唯一。
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)  # 口令哈希。只存哈希，不存明文。
