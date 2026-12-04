# 导入用途说明
# 本模块只定义异常类型，不导入 Web 框架，避免 DAO 为了抛业务错误而依赖 FastAPI。

"""业务层异常：由 core.handlers 转为统一 API 信封，DAO 不依赖 FastAPI。"""


class BusinessError(Exception):
    """可预期的业务失败。异常处理按 status_code 写入信封，不把它当成未处理的 500。

    message 会返回给调用方，不要写入口令、令牌或内部堆栈。
    默认 400；调用方按场景传入 404、409、422 等。
    """

    def __init__(self, message: str, status_code: int = 400):
        """保存对外文案和 HTTP 状态码，并交给 Exception，便于日志打印同一句文案。"""
        self.message = message
        self.status_code = status_code
        super().__init__(message)
