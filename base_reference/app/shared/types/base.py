# 导入用途说明
# pydantic.BaseModel、ConfigDict：请求和响应模型的公共校验配置。

"""Pydantic 请求与响应基类。"""

from pydantic import BaseModel, ConfigDict


class RequestModel(BaseModel):
    """入参：拒绝未声明字段，字符串去掉首尾空格。"""

    # extra=forbid：多传的字段直接校验失败，避免调用方以为未声明字段已经生效。
    # str_strip_whitespace：先去空格，再做最小长度校验，纯空格不能当成有效文本。
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ResponseModel(BaseModel):
    """出参：可从 ORM 对象读取同名字段。"""

    # from_attributes：用模型校验 ORM 对象时读属性，不要求先转成字典。
    model_config = ConfigDict(from_attributes=True)
