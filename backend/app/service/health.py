"""5 个组件的连通性检查（API 2.1）。/api/health 和 scripts/check_env.py 共用。

每项检查都有超时（HEALTH_TIMEOUT_SECONDS），失败只返回异常类名或简短原因，不带口令。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx

from app.core.config import get_settings
from app.core.database import check_connectivity, get_engine, get_redis

ComponentCheck = Callable[[], Awaitable[None]]


class ComponentDown(Exception):
    """检查未通过，message 是给人看的原因。"""


async def check_mysql() -> None:
    await check_connectivity(get_engine())


async def check_redis() -> None:
    if not await get_redis().ping():
        raise ComponentDown("PING 无响应")


async def check_milvus() -> None:
    s = get_settings()
    headers = {"Content-Type": "application/json"}
    token = s.MILVUS_TOKEN.get_secret_value()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(timeout=s.HEALTH_TIMEOUT_SECONDS) as client:
        resp = await client.post(f"{s.MILVUS_URI.rstrip('/')}/v2/vectordb/collections/list", json={}, headers=headers)
    if resp.status_code != 200 or resp.json().get("code") != 0:
        raise ComponentDown(f"Milvus 返回 HTTP {resp.status_code}")


async def check_neo4j() -> None:
    from neo4j import AsyncGraphDatabase

    s = get_settings()
    password = s.NEO4J_PASSWORD.get_secret_value()
    if not password:
        raise ComponentDown("NEO4J_PASSWORD 未配置")
    driver = AsyncGraphDatabase.driver(
        s.NEO4J_URI, auth=(s.NEO4J_USER, password), connection_timeout=s.HEALTH_TIMEOUT_SECONDS
    )
    try:
        await driver.verify_connectivity()
    finally:
        await driver.close()


async def check_minio() -> None:
    from app.core.storage.minio_storage import MinioStorage

    storage = MinioStorage.from_settings()
    await storage.ping()


CHECKS: dict[str, ComponentCheck] = {
    "mysql": check_mysql,
    "redis": check_redis,
    "milvus": check_milvus,
    "neo4j": check_neo4j,
    "minio": check_minio,
}


async def _run(name: str, check: ComponentCheck, limit_s: float) -> tuple[str, bool, str]:
    try:
        async with asyncio.timeout(limit_s):
            await check()
        return name, True, ""
    except TimeoutError:
        return name, False, f"超时（>{limit_s:g}s）"
    except ComponentDown as exc:
        return name, False, str(exc)
    except Exception as exc:  # noqa: BLE001 - 健康检查不能因为某个组件抛错而失败
        return name, False, type(exc).__name__


async def check_all() -> tuple[dict[str, str], dict[str, str]]:
    timeout = get_settings().HEALTH_TIMEOUT_SECONDS + 0.5
    results = await asyncio.gather(*(_run(n, c, timeout) for n, c in CHECKS.items()))
    components = {name: ("up" if ok else "down") for name, ok, _ in results}
    reasons = {name: reason for name, ok, reason in results if not ok}
    return components, reasons
