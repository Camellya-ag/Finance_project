# 导入用途说明
# pydantic.Field：限制登录名长度，并说明 password 承载的是密文。
# scheme.base.RequestModel、ResponseModel：入参拒绝未声明字段并去掉首尾空格；出参可按属性读取。

"""认证相关请求/响应模型。"""

from pydantic import Field

from app.shared.types.base import RequestModel, ResponseModel


class AuthCredentials(RequestModel):
    """登录与注册共用的账号入参。password 只接受前端加密后的密文，明文长度在解密后另校验。"""

    username: str = Field(min_length=3, max_length=50)  # 登录名长度与用户表一致，短于 3 或长于 50 直接拒绝。
    password: str = Field(min_length=1, description="RSA-OAEP 密文 Base64")  # 至少要有密文；空字符串在进解密前就被拒绝。


class TokenResponse(ResponseModel):
    """登录成功后放在响应体里的访问令牌。刷新令牌不走这个字段。"""

    access_token: str  # 调用方后续放入 Authorization，本模型不规定前缀。


class PublicKeyResponse(ResponseModel):
    """当前进程用于加密口令的公钥。只返回公钥，私钥不出这个接口。"""

    public_key: str


class UserMeResponse(ResponseModel):
    """当前登录用户的名称、角色编码和权限码，供前端决定菜单和按钮。"""

    username: str
    roles: list[str]  # 角色编码，不是展示名称。
    permissions: list[str] = Field(default_factory=list)  # 没有任何权限时为空列表，不用 null。
