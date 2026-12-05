"""Neo4j 异步客户端（表设计第六节）：图谱统计、可视化、行业穿透、D5 的图谱工具都经由它访问图库。

- 连接参数读 settings（NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD），进程内单例，惰性创建，启动时不连。
- 图库连不上、认证失败、超时、Cypher 执行失败，一律抛 GraphUnavailableError：
  HTTP 500，message 固定为"图谱服务不可用，无法判断行业穿透"（API 2.10）。
  异常正文可能带地址或语句，只写日志里的异常类型名，不放进响应。
- 只读查询走自动提交事务（不做重试，失败即返回），导入脚本的写入用 write_batch 在一个事务里完成。
- 驱动是异步的，绑定创建它的事件循环；测试和脚本结束时调用 close_neo4j()。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any

from neo4j import AsyncDriver, AsyncGraphDatabase
from neo4j.exceptions import DriverError, Neo4jError

from app.core.config import get_settings
from app.core.exceptions import AppError

logger = logging.getLogger("app.neo4j")

CONNECT_TIMEOUT_SECONDS = 3.0
QUERY_TIMEOUT_SECONDS = 10.0

NODE_LABELS = ("Customer", "Product", "RiskLevel", "Industry", "Market", "FundManager")
REL_TYPES = ("INVESTS_IN", "BELONGS_TO", "MANAGED_BY", "SUITABLE_FOR", "HAS_RISK_LEVEL", "LOCATED_IN")

_FAILURES = (Neo4jError, DriverError, OSError, TimeoutError, asyncio.TimeoutError)


class GraphUnavailableError(AppError):
    """图库不可用：返回 500，调用方据此说明"无法判断行业穿透"（FR-401、架构 4.9）。"""

    http_status = 500
    code = 500
    default_message = "图谱服务不可用，无法判断行业穿透"


class Neo4jClient:
    def __init__(self, uri: str, user: str, password: str) -> None:
        self._uri = uri
        self._auth = (user, password)
        self._driver: AsyncDriver | None = None

    @classmethod
    def from_settings(cls) -> Neo4jClient:
        s = get_settings()
        return cls(s.NEO4J_URI, s.NEO4J_USER, s.NEO4J_PASSWORD.get_secret_value())

    def _session(self):
        if not self._auth[1]:
            logger.error("NEO4J_PASSWORD 未配置")
            raise GraphUnavailableError
        if self._driver is None:
            self._driver = AsyncGraphDatabase.driver(
                self._uri, auth=self._auth, connection_timeout=CONNECT_TIMEOUT_SECONDS
            )
        return self._driver.session()

    @staticmethod
    def _fail(exc: BaseException) -> GraphUnavailableError:
        logger.error("Neo4j 访问失败: %s", type(exc).__name__)
        return GraphUnavailableError()

    async def read(self, query: str, **params: Any) -> list[dict[str, Any]]:
        """执行只读 Cypher，返回记录列表（每条是 dict）。"""

        async def _run() -> list[dict[str, Any]]:
            async with self._session() as session:
                result = await session.run(query, params)
                return await result.data()

        try:
            return await asyncio.wait_for(_run(), QUERY_TIMEOUT_SECONDS)
        except GraphUnavailableError:
            raise
        except _FAILURES as exc:
            raise self._fail(exc) from exc

    async def write_batch(self, statements: Sequence[tuple[str, dict[str, Any]]]) -> None:
        """在一个事务里依次执行多条写语句，任何一条失败整体回滚。"""

        async def _run() -> None:
            async with self._session() as session:
                tx = await session.begin_transaction()
                try:
                    for query, params in statements:
                        await (await tx.run(query, params)).consume()
                    await tx.commit()
                finally:
                    await tx.close()

        try:
            await asyncio.wait_for(_run(), QUERY_TIMEOUT_SECONDS * 3)
        except GraphUnavailableError:
            raise
        except _FAILURES as exc:
            raise self._fail(exc) from exc

    async def run_schema(self, statements: Sequence[str]) -> None:
        """建约束、索引这类模式语句：不能和写数据放在同一个事务，逐条自动提交。"""

        async def _run() -> None:
            async with self._session() as session:
                for query in statements:
                    await (await session.run(query)).consume()

        try:
            await asyncio.wait_for(_run(), QUERY_TIMEOUT_SECONDS * 3)
        except GraphUnavailableError:
            raise
        except _FAILURES as exc:
            raise self._fail(exc) from exc

    async def close(self) -> None:
        if self._driver is not None:
            await self._driver.close()
            self._driver = None


_client: Neo4jClient | None = None


def get_neo4j() -> Neo4jClient:
    """进程内单例。FastAPI 依赖和服务层都用它；测试用 dependency_overrides 换成指向别处的客户端。"""
    global _client
    if _client is None:
        _client = Neo4jClient.from_settings()
    return _client


async def close_neo4j() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None
