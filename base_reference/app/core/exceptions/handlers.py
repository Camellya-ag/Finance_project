# 导入用途说明
# logging：按异常种类写入信息、警告或错误日志。
# fastapi.FastAPI、HTTPException、Request：注册处理器，并取得请求方法和路径。
# fastapi.exceptions.RequestValidationError：请求体或查询参数未通过模型校验。
# fastapi.responses.JSONResponse：用统一信封返回，不使用框架默认的错误体。
# core.errors.BusinessError：业务层主动抛出的可预期失败。
# core.responses.ApiResponse：失败响应也使用 code、message、data。
# core.validation_messages：把校验错误和常见英文 detail 收成中文 message。

"""全局异常 → code / message / data 信封。"""

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.exceptions.errors import BusinessError
from app.core.responses.responses import ApiResponse
from app.core.exceptions.validation_messages import (
    normalize_http_detail_message,
    validation_errors_message,
)

logger = logging.getLogger(__name__)


def _message_from_detail(detail) -> str:
    """从 HTTPException.detail 取出给调用方看的一句文案。

    字符串先做常见英文整句对照。字典优先取 message。
    校验错误列表交给 validation_messages。无法识别时用固定的失败文案。
    """
    if detail is None:
        return "请求失败"
    if isinstance(detail, str):
        return normalize_http_detail_message(detail)
    if isinstance(detail, dict):
        # 业务代码常把说明放在 message 里，避免把整份字典直接显示出来。
        if "message" in detail and isinstance(detail["message"], str):
            return detail["message"]
        return str(detail)
    if isinstance(detail, list) and detail:
        return validation_errors_message(detail)
    return "请求失败"


def register_exception_handlers(app: FastAPI) -> None:
    """注册全局异常 → 统一 JSON 信封；同时按级别写日志（见 102904）。

    日志去向（与 logging_config 配合）：
    - logger 名为 core.handlers，一般落在 logs/system/
    - ERROR / exception → 还会进 logs/error/
    - 422、404 等 WARNING 不进 error 目录
    """
    @app.exception_handler(BusinessError)
    async def business_error_handler(request: Request, exc: BusinessError):
        """可预期的业务失败。状态码和文案都来自异常，记信息日志，不当成服务器错误。"""
        logger.info(
            "%s %s 业务异常 [%s]: %s",
            request.method,
            request.url.path,
            exc.status_code,
            exc.message,
        )
        body = ApiResponse(code=exc.status_code, message=exc.message, data=None)
        return JSONResponse(status_code=exc.status_code, content=body.model_dump())

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        """框架抛出的 HTTP 异常。5xx 记错误，4xx 记警告，其余记信息；响应只留一句 message。"""
        message = _message_from_detail(exc.detail)
        if exc.status_code >= 500:
            logger.error("%s %s HTTP %s: %s", request.method, request.url.path, exc.status_code, message)
        elif exc.status_code >= 400:
            logger.warning(
                "%s %s HTTP %s: %s",
                request.method,
                request.url.path,
                exc.status_code,
                message,
            )
        else:
            logger.info(
                "%s %s HTTP %s: %s",
                request.method,
                request.url.path,
                exc.status_code,
                message,
            )
        body = ApiResponse(code=exc.status_code, message=message, data=None)
        return JSONResponse(status_code=exc.status_code, content=body.model_dump())

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        """请求未通过模型校验。固定 422，不把框架的英文错误结构返回给调用方。"""
        message = validation_errors_message(exc.errors())
        logger.warning(
            "%s %s 参数校验失败: %s",
            request.method,
            request.url.path,
            message or "参数校验失败",
        )
        body = ApiResponse(code=422, message=message or "参数校验失败", data=None)
        return JSONResponse(status_code=422, content=body.model_dump())

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        """未分类异常。日志保留堆栈，响应只给固定文案，不把内部错误返回给调用方。"""
        logger.exception("未处理异常 %s %s", request.method, request.url.path)
        body = ApiResponse(code=500, message="服务器内部错误", data=None)
        return JSONResponse(status_code=500, content=body.model_dump())
