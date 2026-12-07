"""请求与响应模型（Pydantic v2）。时间按 ISO 8601 带 +08:00 输出（API 1.1）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer

_BJ = timezone(timedelta(hours=8))


def _iso_bj(value: datetime) -> str:
    # 库里的 DATETIME 是北京时间（连接已 SET time_zone='+08:00'），无时区时直接标上 +08:00
    if value.tzinfo is None:
        value = value.replace(tzinfo=_BJ)
    return value.astimezone(_BJ).isoformat(timespec="seconds")


BjDatetime = Annotated[datetime, PlainSerializer(_iso_bj, return_type=str, when_used="json")]


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- 认证
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=72)


class LoginUser(_Out):
    id: int
    username: str
    user_type: str
    role: str
    display_name: str
    # 登录者本人全名（OQ-44），只在登录响应里给，供本人界面顶栏和欢迎语；display_name 仍是掩码值
    real_name: str


class LoginData(_Out):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105
    expires_in: int
    user: LoginUser


# ---------------------------------------------------------------- 健康检查
class HealthData(BaseModel):
    status: Literal["ok", "degraded"]
    components: dict[str, Literal["up", "down"]]
    # 组件 down 时的简短原因（不含口令和内部地址以外的细节）
    reasons: dict[str, str] = Field(default_factory=dict)


# ---------------------------------------------------------------- 管理：角色与权限
class PermissionOut(_Out):
    id: int
    code: str
    name: str
    module: str


class PermissionGroup(BaseModel):
    module: str
    permissions: list[PermissionOut]


class RoleBrief(_Out):
    id: int
    code: str
    name: str
    is_builtin: bool
    status: str


class RoleOut(RoleBrief):
    remark: str | None = None
    permissions: list[str] = Field(default_factory=list, description="权限码")
    create_time: BjDatetime | None = None
    update_time: BjDatetime | None = None


class RoleCreate(BaseModel):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$", description="小写字母开头，2-32 位小写字母、数字、下划线")
    name: str = Field(min_length=1, max_length=50)
    remark: str | None = Field(default=None, max_length=255)


class RoleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    remark: str | None = Field(default=None, max_length=255)
    status: Literal["启用", "停用"] | None = None


class RolePermissionsReplace(BaseModel):
    permission_ids: list[Annotated[int, Field(gt=0)]] = Field(max_length=500)


# ---------------------------------------------------------------- 管理：用户
class UserRolesReplace(BaseModel):
    role_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=50)


class AdminUserOut(_Out):
    """员工视图（API 1.5）：姓名全名，证件号、手机号掩码；银行卡、邮箱、地址不返回。"""

    id: int
    username: str
    user_type: str
    employee_role: str | None
    customer_level: str | None
    status: str
    real_name: str
    phone: str | None
    id_card: str | None
    last_login_time: BjDatetime | None
    create_time: BjDatetime | None
    roles: list[RoleBrief]
