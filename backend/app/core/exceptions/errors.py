"""业务与协议层异常。本模块不依赖 Web 框架，领域服务可以直接抛。

HTTP 状态码只表示协议层结果，业务结果看 code（API 1.3）：
- 400 / 401 / 403 / 404 / 500：code 与 HTTP 状态码相同。
- 1001–1005：业务码，HTTP 一律 200。
message 会返回给调用方，不要写入口令、令牌、SQL 原文或堆栈。
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any


class BizCode(IntEnum):
    LLM_FAILED = 1001  # LLM 调用失败（主备都失败）
    KB_NO_RESULT = 1002  # 知识库检索无结果
    SQL_GEN_FAILED = 1003  # SQL 生成失败
    RISK_RULE_TRIGGERED = 1004  # 风控规则触发：本期不返回，只保留（架构 4.11）
    SUITABILITY_MISMATCH = 1005  # 适当性不匹配，data.reason_code 说明原因


class AppError(Exception):
    """所有可预期失败的基类。"""

    http_status: int = 400
    code: int = 400
    default_message: str = "请求失败"

    def __init__(self, message: str | None = None, *, data: Any = None) -> None:
        self.message = message or self.default_message
        self.data = data
        super().__init__(self.message)


class BadRequestError(AppError):
    http_status = 400
    code = 400
    default_message = "参数错误"


class UnauthorizedError(AppError):
    http_status = 401
    code = 401
    default_message = "未认证"


class ForbiddenError(AppError):
    http_status = 403
    code = 403
    default_message = "不允许执行该操作"


class NotFoundError(AppError):
    http_status = 404
    code = 404
    default_message = "资源不存在"


class BusinessError(AppError):
    """业务码 1001–1005，HTTP 状态码 200。"""

    http_status = 200

    def __init__(self, code: BizCode | int, message: str, *, data: Any = None) -> None:
        code = int(code)
        if code not in {c.value for c in BizCode}:
            raise ValueError(f"业务码必须在 1001–1005 之间: {code}")
        self.code = code
        super().__init__(message, data=data)
