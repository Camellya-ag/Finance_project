"""日志配置（拷自基项目 logging_config.py 后修改）。

与基项目的差异：
- 目录来自配置项 LOG_DIR（默认 backend/logs），不再按业务模块分子目录。
- 两个文件：info.log（INFO 及以上，全部）和 error.log（ERROR 及以上）；另有 audit.log
  只收 app.audit（授权拒绝、授权变更，NFR-13）。
- 每条日志经过脱敏：SensitiveDataFilter 先处理消息，MaskingFormatter 再对整行（含异常堆栈）
  做一次 mask_text，保证证件号、手机号、银行卡不以明文落盘（架构 4.10）。
- 行格式带 trace_id，与响应头 X-Trace-Id 一致（NFR-05）。
- 关闭 Uvicorn 自带访问日志（它会记完整 URL 含查询串），访问日志改由 TraceIdMiddleware 写 app.access。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from app.core.mask import mask_text
from app.core.middleware.request_context import TraceIdFilter

_CUSTOM_ATTR = "_wealth_handler"
_FORMAT = "%(asctime)s | %(levelname)s | %(trace_id)s | %(name)s | %(filename)s:%(lineno)d | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"


class SensitiveDataFilter(logging.Filter):
    """把消息（含格式化参数）先渲染再脱敏，之后 args 置空，避免格式化器再拼一次明文。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - 格式串与参数不匹配时保留原样，由 logging 自己报错
            return True
        record.msg = mask_text(message)
        record.args = None
        return True


class MaskingFormatter(logging.Formatter):
    """整行再脱敏一次，覆盖异常堆栈、extra 字段等 Filter 碰不到的部分。"""

    def format(self, record: logging.LogRecord) -> str:
        return mask_text(super().format(record)) or ""


class _AuditOnlyFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.name.startswith("app.audit")


def _decorate(handler: logging.Handler, level: int) -> logging.Handler:
    handler.setLevel(level)
    handler.setFormatter(MaskingFormatter(_FORMAT, datefmt=_DATEFMT))
    handler.addFilter(TraceIdFilter())
    handler.addFilter(SensitiveDataFilter())
    setattr(handler, _CUSTOM_ATTR, True)
    return handler


def setup_logging(log_dir: Path, level: str = "INFO") -> None:
    """应用启动时调用一次。重复调用（如 --reload）不会叠加 Handler。"""
    root = logging.getLogger()
    if any(getattr(h, _CUSTOM_ATTR, False) for h in root.handlers):
        return
    log_dir.mkdir(parents=True, exist_ok=True)
    base_level = getattr(logging, level.upper(), logging.INFO)
    root.setLevel(base_level)

    root.addHandler(_decorate(logging.StreamHandler(sys.stdout), base_level))
    root.addHandler(_decorate(logging.FileHandler(log_dir / "info.log", encoding="utf-8"), logging.INFO))
    root.addHandler(_decorate(logging.FileHandler(log_dir / "error.log", encoding="utf-8"), logging.ERROR))
    audit = _decorate(logging.FileHandler(log_dir / "audit.log", encoding="utf-8"), logging.INFO)
    audit.addFilter(_AuditOnlyFilter())
    root.addHandler(audit)

    # Uvicorn 访问日志带查询串，关掉；访问日志由 app.access 写
    uv_access = logging.getLogger("uvicorn.access")
    uv_access.handlers.clear()
    uv_access.propagate = False
    uv_access.disabled = True
    # SQLAlchemy 的 SQL 回显会带参数，保持 WARNING
    for name in ("sqlalchemy.engine", "sqlalchemy.pool", "asyncmy", "neo4j", "urllib3", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def close_logging_handlers() -> None:
    """应用关闭时释放文件句柄（Windows 下否则删不掉日志）。"""
    root = logging.getLogger()
    for handler in root.handlers[:]:
        if getattr(handler, _CUSTOM_ATTR, False):
            handler.close()
            root.removeHandler(handler)
