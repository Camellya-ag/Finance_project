"""异步数据库引擎与会话（SQLAlchemy 2.0 AsyncSession + asyncmy，架构 D-07）。

- app_rw → 业务库 wealth，领域服务使用。
- nl2sql_ro → 只读库 wealth_ro，只给数据分析 Agent 的 sql_executor（D4 起使用）。
- 每个新连接执行 SET time_zone='+08:00'，不改本机 MySQL 的全局设置（架构五、表设计一）。
- 启动时不做任何 DDL：没有 create_all，也没有 ALTER。check_connectivity 只执行 SELECT 1。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy import event, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

_engines: dict[str, AsyncEngine] = {}
_sessionmaker: async_sessionmaker[AsyncSession] | None = None

TIME_ZONE_SQL = "SET time_zone = '+08:00'"


def _url(user: str, password: str, database: str) -> URL:
    s = get_settings()
    return URL.create(
        "mysql+asyncmy",
        username=user,
        password=password,
        host=s.MYSQL_HOST,
        port=s.MYSQL_PORT,
        database=database,
        query={"charset": "utf8mb4"},
    )


def _attach_session_init(engine: AsyncEngine, statements: list[str]) -> None:
    """在每个新建的 DBAPI 连接上执行会话级设置。连接池复用连接时不重复执行。"""

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection, _record):  # pragma: no cover - 由驱动回调
        cursor = dbapi_connection.cursor()
        try:
            for sql in statements:
                cursor.execute(sql)
        finally:
            cursor.close()


def _build_engine(kind: str) -> AsyncEngine:
    s = get_settings()
    if kind == "rw":
        url = _url(s.APP_RW_USER, s.APP_RW_PASSWORD.get_secret_value(), s.MYSQL_DB)
        init = [TIME_ZONE_SQL]
    elif kind == "ro":
        url = _url(s.NL2SQL_RO_USER, s.NL2SQL_RO_PASSWORD.get_secret_value(), s.MYSQL_RO_DB)
        init = [TIME_ZONE_SQL, f"SET SESSION max_execution_time = {int(s.NL2SQL_MAX_EXECUTION_MS)}"]
    else:  # pragma: no cover
        raise ValueError(kind)
    engine = create_async_engine(
        url,
        pool_size=s.DB_POOL_SIZE,
        max_overflow=s.DB_MAX_OVERFLOW,
        pool_recycle=s.DB_POOL_RECYCLE_SECONDS,
        pool_pre_ping=True,
    )
    _attach_session_init(engine, init)
    return engine


def get_engine() -> AsyncEngine:
    """业务库引擎（app_rw）。第一次调用时创建。"""
    if "rw" not in _engines:
        _engines["rw"] = _build_engine("rw")
    return _engines["rw"]


def get_ro_engine() -> AsyncEngine:
    """只读库引擎（nl2sql_ro）。第一次调用时创建。"""
    if "ro" not in _engines:
        _engines["ro"] = _build_engine("ro")
    return _engines["ro"]


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(get_engine(), expire_on_commit=False, autoflush=False)
    return _sessionmaker


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：一次请求一个会话。异常时回滚，提交由领域服务显式调用。"""
    async with get_sessionmaker()() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def check_connectivity(engine: AsyncEngine) -> None:
    """只执行 SELECT 1，失败时抛出原异常。"""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def dispose_engines() -> None:
    global _sessionmaker
    for engine in _engines.values():
        await engine.dispose()
    _engines.clear()
    _sessionmaker = None
