# 导入用途说明
# logging：访问摘要写入名为 app.http 的日志器，由日志配置落到 http 目录。
# time：用单调时钟计算单次请求耗时，不受系统时间回拨影响。
# fastapi.FastAPI、Request：注册中间件，并读取路径、方法和请求头。
# starlette.middleware.base.BaseHTTPMiddleware：在下游处理完成后再记录状态码和耗时。

"""HTTP 访问日志中间件。

每个业务请求（除 /docs 等）在结束后打一行摘要到 logger app.http，
由 logging_config 写入 logs/http/{日期}.log。

与 uvicorn 自带的 access log 区别：
- main.py 里 uvicorn access_log=False，避免同一条请求打两行。
- 这里可以记录 request/response headers、耗时；超过 5 秒用 WARNING 标记慢请求。

注册方式：main.py 中 register_access_log_middleware(app)（在 CORS 等中间件附近）。
"""

import logging
import time

from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware

http_logger = logging.getLogger("app.http")

# 文档与静态资源访问频繁但无业务价值，跳过不写 http 日志
_SKIP_PREFIXES = ("/docs", "/redoc", "/openapi.json")
_SKIP_EXACT = frozenset({"/favicon.ico"})
# 日志里不输出这些头，降低泄露 token / Cookie 的风险
_SENSITIVE_HEADERS = frozenset({"authorization", "cookie", "set-cookie"})


def _header_dict(headers) -> dict[str, str]:
    """复制请求或响应头，去掉认证和 Cookie 相关头，避免令牌落入访问日志。"""
    return {k: v for k, v in headers.items() if k.lower() not in _SENSITIVE_HEADERS}


class AccessLogMiddleware(BaseHTTPMiddleware):
    """Starlette 中间件：先 await 下游处理，再记耗时和响应码。"""

    async def dispatch(self, request: Request, call_next):
        """文档和静态资源直接放行。其余请求等下游返回后记一行，满 5 秒记为慢请求。"""
        path = request.url.path
        if path in _SKIP_EXACT or path.startswith(_SKIP_PREFIXES):
            return await call_next(request)

        start = time.perf_counter()
        response = await call_next(request)
        elapsed_s = time.perf_counter() - start

        message = (
            f"url={request.url} method={request.method} "
            f"request_headers={_header_dict(request.headers)} "
            f"response_status={response.status_code} "
            f"response_headers={_header_dict(response.headers)} "
            f"elapsed={elapsed_s:.3f}s"
        )
        if elapsed_s >= 5:
            http_logger.warning("%s (slow >=5s)", message)
        else:
            http_logger.info(message)
        return response


def register_access_log_middleware(app: FastAPI) -> None:
    """把访问日志中间件挂到应用上。调用时机见模块说明，需靠近其他中间件注册。"""
    app.add_middleware(AccessLogMiddleware)
