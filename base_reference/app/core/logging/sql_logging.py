# 导入用途说明
# logging：将 SQL 模板或显式展开后的 SQL 写入 app.sql 日志器。
# datetime.date、datetime：把日期和时间参数收成 SQL 字面量。
# typing.Any：语句参数可能是字典、序列或空。
# sqlalchemy.event：在游标执行前监听同步引擎。
# sqlalchemy.engine.Engine：监听对象是同步引擎，不是异步引擎本身。

"""SQL 执行日志：默认记录 SQL 模板，显式启用时才展开参数。

为什么单独做这个模块？
- SQLAlchemy 默认日志是「SQL 模板 + 参数字典」，里面有 %(is_deleted_1)s，不能粘贴到客户端。
- 本模块监听 engine 的 before_cursor_execute，默认保留占位符；SQL_LOG_PARAMETERS=true 时展开参数。
- app.sql 已在 logging_config 里配置为只写 logs/sql/，格式与其他日志一致（时间、级别、模块名等），
  启用参数展开时 message 段是可执行 SQL，可能包含敏感数据。

在 database.py 里：create_engine 后调用 register_sql_execution_logging(engine)。
实际注册在异步引擎的同步门面 sync_engine 上。异步会话执行语句时仍会触发该事件。
驱动是 asyncmy，占位符为 %(name)s 和 %s；是否展开由环境变量决定。
executemany 一批多组参数时不按行展开，直接跳过。
"""

import logging
import os
from datetime import date, datetime
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine

# 与 logging_config._attach_category_logger("app.sql", "sql", ...) 对应
sql_logger = logging.getLogger("app.sql")

# 同一个 engine 只注册一次监听（reload 或重复 import 时防重复）
_listened_engine_ids: set[int] = set()


def _sql_literal(value: Any) -> str:
    """把 Python 参数值转成 SQL 字面量字符串（用于替换占位符）。"""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, datetime):
        return f"'{value.strftime('%Y-%m-%d %H:%M:%S')}'"
    if isinstance(value, date):
        return f"'{value.isoformat()}'"
    if isinstance(value, bytes):
        return "X'" + value.hex() + "'"
    # 字符串：转义反斜杠和单引号，避免拼出的 SQL 语法错误
    text = str(value).replace("\\", "\\\\").replace("'", "''")
    return f"'{text}'"


def executable_sql(statement: str, parameters: Any) -> str:
    """把 pymysql 风格的占位符替换成字面量，得到完整 SQL。

    支持：
    - 命名参数：WHERE id = %(id)s  +  {"id": 1}
    - 位置参数：WHERE id = %s      +  (1,)
    asyncmy 仍使用这两种占位符。这里只为写日志替换，不改发往数据库的原语句。
    """
    sql = statement.strip()
    if not parameters:
        return sql
    if isinstance(parameters, dict):
        # 先替换较长的 key，避免 %(a)s 误伤 %(ab)s 的子串（按 key 长度降序）
        for key in sorted(parameters.keys(), key=len, reverse=True):
            sql = sql.replace(f"%({key})s", _sql_literal(parameters[key]))
        return sql
    if isinstance(parameters, (list, tuple)):
        parts: list[str] = []
        idx = 0
        i = 0
        while i < len(statement):
            if statement.startswith("%s", i) and idx < len(parameters):
                parts.append(_sql_literal(parameters[idx]))
                i += 2
                idx += 1
            else:
                parts.append(statement[i])
                i += 1
        return "".join(parts).strip()
    return sql


def register_sql_execution_logging(engine: Engine) -> None:
    """在数据库引擎上注册「执行前打日志」的钩子。

    监听对象是同步引擎。database.py 传入的是异步引擎的 sync_engine。
    """
    engine_id = id(engine)
    if engine_id in _listened_engine_ids:
        return
    _listened_engine_ids.add(engine_id)

    @event.listens_for(engine, "before_cursor_execute")
    def _log_executable_sql(
        _conn,
        _cursor,
        statement: str,
        parameters: Any,
        _context,
        executemany,
    ) -> None:
        """记录单条 SQL；executemany 的多组参数不按行展开。"""
        # 批量 executemany 不逐条打，避免日志爆炸
        # 多组参数不按行展开成多条可执行 SQL。
        if executemany:
            return
        # 默认只记录 SQL 模板，避免参数中的个人信息或口令哈希落盘；显式开启才展开。
        detailed = os.getenv("SQL_LOG_PARAMETERS", "false").lower() in ("1", "true", "yes")
        sql = executable_sql(statement, parameters) if detailed else statement.strip()
        if sql:
            sql_logger.info("%s", sql)
