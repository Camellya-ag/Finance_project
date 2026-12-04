# 导入用途说明
# logging：根日志、级别过滤，以及按目录写文件的 Handler。
# os：定位项目根目录、创建 logs 目录，并读取 SQL 日志级别。
# sys：控制台输出；初始化失败时把原因写到错误输出。
# threading：按日写文件时避免并发请求把同一行写乱。
# datetime.datetime、timedelta、timezone：日志文件名按东八区切日。
# typing.TextIO：按日打开的文本文件流。

"""全局日志配置（入口：main.py 里调用 setup_logging()）。

整体思路（先读这段再看类）：
1. Python 标准库 logging：业务代码 logger.info() → 默认向上冒泡到「根 logger」。
2. 根 logger 上挂了多个 Handler，同一条日志可能被多个 Handler 各写一份（例如 ERROR 既写业务目录又写 error/）。
3. 磁盘目录在 student_system-master/logs/ 下，按「业务 / http / sql / llm / error」分子文件夹；
   每个文件夹里按北京时间每天一个文件，文件名如 2026年10月29日.log。

谁写到哪里（速查）：
- api.* / dao.* 的 DEBUG~WARNING → logs/{students|classes|...}/日期.log（BusinessRoutedDailyHandler）
- api.* / dao.* 的 ERROR 及以上 → logs/error/日期.log（根上的 error Handler）
- app.http（中间件）→ logs/http/（单独 logger，不经过业务路由）
- app.llm（大模型）→ logs/llm/
- app.sql（SQL 监听）→ logs/sql/（见 sql_logging.py）
- 行格式含 request_id，HTTP 请求内各 logger 同 id（见 request_context.py）
- 控制台 → 开发时 DEBUG 全量

reload 时 uvicorn 会重复 import：用 _custom_wmk 标记避免 Handler 叠加上百个。
"""

import logging
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from typing import TextIO

from app.core.middleware.request_context import RequestIdFilter

# 挂在我们自己创建的 Handler 上，用于识别、关闭、防重复注册
_CUSTOM_ATTR = "_custom_wmk"
# setup_logging 创建的所有 Handler，close_logging_handlers 统一释放文件句柄
_ALL_HANDLERS: list[logging.Handler] = []

# 日志文件名里的「今天」按东八区算，与 database 里会话时区一致
_BEIJING = timezone(timedelta(hours=8))
# 与 api 包下模块名一致，用来决定 logs 下子目录名
_API_MODULES = frozenset(
    {"students", "scores", "employments", "classes", "teachers", "stats"}
)


def _project_root() -> str:
    """student_system-master 根目录，用来拼接 logs 路径。"""
    from app.core.config.paths import PROJECT_ROOT

    return str(PROJECT_ROOT)


def _logs_root() -> str:
    """日志根目录。目录不存在时创建；创建失败由 setup_logging 捕获。"""
    path = os.path.join(_project_root(), "logs")
    os.makedirs(path, exist_ok=True)
    return path


def chinese_date_label(when: datetime | None = None) -> str:
    """返回日志文件名中的日期部分，例如 2026年10月29日。"""
    dt = when or datetime.now(_BEIJING)
    return dt.strftime("%Y年%m月%d日")


def business_folder_from_logger(name: str) -> str:
    """根据 logging.getLogger(__name__) 的名字，决定写入 logs 下的哪个子目录。

    示例：
    - api.students → students
    - dao.classes_dao → classes
    - core.handlers → system
    app.http / app.sql 在中间件和 SQL 模块里单独配置，这里仅作路由参考。
    """
    if name.startswith("app.http"):
        return "http"
    if name.startswith("app.llm"):
        return "llm"
    if name.startswith("sqlalchemy.engine"):
        return "sql"
    parts = name.split(".")
    if len(parts) >= 2:
        if parts[0] == "api" and parts[1] in _API_MODULES:
            return parts[1]
        if parts[0] == "dao" and parts[1].endswith("_dao"):
            stem = parts[1][:-4]  # students_dao → students
            if stem in _API_MODULES or stem == "stat":
                return "stats" if stem == "stat" else stem
    return "system"


class _MaxLevelFilter(logging.Filter):
    """只放行 levelno <= max_level 的日志（用于业务 Handler 不收 ERROR）。"""

    def __init__(self, max_level: int) -> None:
        super().__init__()
        self.max_level = max_level

    def filter(self, record: logging.LogRecord) -> bool:
        """放行不超过上限的级别。业务分目录因此不接收 ERROR，错误留给 error 目录。"""
        return record.levelno <= self.max_level


class ChineseDailyFileHandler(logging.Handler):
    """把日志写入单个 category 目录下的「当日」文件。

    category 例如 "error"、"students"；完整路径：
    logs/{category}/{YYYY年MM月DD日}.log

    过了午夜（北京时间）后，下一次 emit 会自动关闭旧文件、打开新日期的文件。
    """

    def __init__(self, category: str, level: int = logging.NOTSET) -> None:
        super().__init__(level)
        self.category = category
        self._lock = threading.Lock()  # 多线程请求同时写日志时避免交错
        self._current_date: str | None = None
        self._stream: TextIO | None = None

    def _path_for_date(self, date_label: str) -> str:
        """当日日志文件的完整路径，并确保该分类子目录存在。"""
        folder = os.path.join(_logs_root(), self.category)
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, f"{date_label}.log")

    def _ensure_stream(self) -> TextIO:
        """若日期变了或尚未打开文件，则打开对应路径（追加模式）。"""
        date_label = chinese_date_label()
        if date_label != self._current_date or self._stream is None:
            if self._stream is not None:
                self._stream.close()
            path = self._path_for_date(date_label)
            self._stream = open(path, "a", encoding="utf-8")
            self._current_date = date_label
        return self._stream

    def emit(self, record: logging.LogRecord) -> None:
        # Handler 级别 + Formatter 在这里把 LogRecord 变成一行文本
        try:
            with self._lock:
                stream = self._ensure_stream()
                stream.write(self.format(record) + "\n")
                stream.flush()
        except OSError:
            self.handleError(record)

    def close(self) -> None:
        """关闭当前日期文件，避免进程退出后句柄仍占用日志。"""
        with self._lock:
            if self._stream is not None:
                self._stream.close()
                self._stream = None
            self._current_date = None
        super().close()


class BusinessRoutedDailyHandler(logging.Handler):
    """挂在根 logger 上的「分拣员」：把 DEBUG~WARNING 按模块名分到各业务目录。

    工作流程：
    1. 根 logger 收到 api.students 的一条 info
    2. emit() 算出 folder=students
    3. 转交给 logs/students/ 对应的 ChineseDailyFileHandler 真正写盘

    ERROR 不在此处理（交给 logs/error/）；http/sql 专用 logger 也不在此处理。
    """

    def __init__(self) -> None:
        # 级别设为 DEBUG，这样 INFO、WARNING 都能进来；ERROR 在 emit 里手动跳过
        super().__init__(logging.DEBUG)
        self._lock = threading.Lock()
        # 懒创建：第一次有 students 日志时才创建 students 子 Handler
        self._handlers: dict[str, ChineseDailyFileHandler] = {}

    def _handler_for(self, folder: str) -> ChineseDailyFileHandler:
        """按业务目录复用子 Handler。第一次写到该目录时才创建。"""
        if folder not in self._handlers:
            self._handlers[folder] = ChineseDailyFileHandler(folder, logging.DEBUG)
            self._handlers[folder].setFormatter(self.formatter)
        return self._handlers[folder]

    def emit(self, record: logging.LogRecord) -> None:
        """ERROR 以及 http、sql 不在这里落盘，避免和专用目录各写一遍。"""
        if record.levelno >= logging.ERROR:
            return
        folder = business_folder_from_logger(record.name)
        if folder in ("http", "sql", "llm"):
            return
        with self._lock:
            self._handler_for(folder).emit(record)

    def close(self) -> None:
        """关闭已经懒创建的各业务目录 Handler。"""
        with self._lock:
            for handler in self._handlers.values():
                handler.close()
            self._handlers.clear()
        super().close()


def _formatter() -> logging.Formatter:
    """全项目统一行格式；%(name)s 即模块 logger 名，%(request_id)s 便于全链路 grep。"""
    return logging.Formatter(
        "%(asctime)s | %(levelname)s | %(request_id)s | %(name)s | %(filename)s:%(lineno)d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _with_request_id_filter(handler: logging.Handler) -> logging.Handler:
    handler.addFilter(RequestIdFilter())
    return handler


def _mark_and_track(handler: logging.Handler) -> logging.Handler:
    """打上自定义标记并登记。关闭和重载时只撤掉这批 Handler。"""
    setattr(handler, _CUSTOM_ATTR, True)
    _ALL_HANDLERS.append(handler)
    return handler


def _has_custom_handlers(logger: logging.Logger) -> bool:
    """该日志器是否已经挂过本模块的 Handler，用来跳过重载时的重复注册。"""
    return any(getattr(h, _CUSTOM_ATTR, False) for h in logger.handlers)


def _attach_category_logger(
    logger_name: str,
    category: str,
    level: int,
    *,
    formatter: logging.Formatter | None = None,
) -> None:
    """给指定名字的 logger 单独挂一个「只写某目录」的 Handler。

    propagate=False：日志不再冒泡到根 logger，避免 http/sql 被 BusinessRoutedDailyHandler 再写一遍。
    """
    log = logging.getLogger(logger_name)
    if _has_custom_handlers(log):
        return
    log.setLevel(level)
    log.propagate = False
    handler = _with_request_id_filter(_mark_and_track(ChineseDailyFileHandler(category, level)))
    handler.setFormatter(formatter or _formatter())
    log.addHandler(handler)


def setup_logging() -> None:
    """应用启动时调用一次（main.py 最前面）。已配置过则直接返回。"""
    root = logging.getLogger()
    if _has_custom_handlers(root):
        return

    try:
        fmt = _formatter()
        sql_level_name = os.getenv("SQL_LOG_LEVEL", "INFO").upper()
        sql_level = getattr(logging, sql_level_name, logging.INFO)

        root.setLevel(logging.DEBUG)

        # 1) 终端输出，方便本地调试
        console = _with_request_id_filter(_mark_and_track(logging.StreamHandler(sys.stdout)))
        console.setFormatter(fmt)
        console.setLevel(logging.DEBUG)
        root.addHandler(console)

        # 2) 业务分目录（仅 DEBUG~WARNING）
        business_handler = _with_request_id_filter(_mark_and_track(BusinessRoutedDailyHandler()))
        business_handler.setFormatter(fmt)
        business_handler.addFilter(_MaxLevelFilter(logging.WARNING))
        root.addHandler(business_handler)

        # 3) 全项目 ERROR 汇总到 logs/error/
        error_handler = _with_request_id_filter(_mark_and_track(ChineseDailyFileHandler("error", logging.ERROR)))
        error_handler.setFormatter(fmt)
        root.addHandler(error_handler)

        # 4) HTTP、SQL、大模型专用通道
        _attach_category_logger("app.sql", "sql", sql_level)
        _attach_category_logger("app.http", "http", logging.DEBUG)
        _attach_category_logger("app.llm", "llm", logging.DEBUG)

        # 关闭 SQLAlchemy 自带 SQL 打印（带 %(param)s，且与 app.sql 重复）
        engine_logger = logging.getLogger("sqlalchemy.engine")
        engine_logger.setLevel(logging.WARNING)
        engine_logger.propagate = False

        logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)
        logging.getLogger("sqlalchemy.dialects").setLevel(logging.WARNING)
        logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

        logging.getLogger("app").info("日志已初始化，根目录: %s", _logs_root())
    except OSError as exc:
        print(f"[日志配置] 初始化失败: {exc}", file=sys.stderr)


def close_logging_handlers() -> None:
    """应用关闭时调用（main lifespan），释放 logs 文件句柄，避免 Windows 删不掉日志。"""
    for handler in _ALL_HANDLERS[:]:
        if getattr(handler, _CUSTOM_ATTR, False):
            handler.close()
    for logger in (
        logging.getLogger(),
        logging.getLogger("app.sql"),
        logging.getLogger("app.http"),
        logging.getLogger("app.llm"),
    ):
        for handler in logger.handlers[:]:
            if getattr(handler, _CUSTOM_ATTR, False):
                logger.removeHandler(handler)
    _ALL_HANDLERS.clear()
