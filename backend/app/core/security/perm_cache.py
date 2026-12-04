"""用户权限码缓存：Redis Set perm:{user_id}，TTL 5 分钟（表设计第八节、架构 4.2）。

- 授权变更（改角色绑定、改角色授权、停用/启用角色）提交后删除相关用户的键。
- Redis 不可用时直接查库（结果总是最新的，只是慢一些），不因缓存故障放行或拒绝。
- 空集合用哨兵成员占位，避免没有任何权限的用户每次都穿透到数据库。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.database import get_redis

logger = logging.getLogger(__name__)

_EMPTY = "__none__"


def perm_key(user_id: int) -> str:
    return f"perm:{user_id}"


async def get_cached(user_id: int) -> set[str] | None:
    try:
        members = await get_redis().smembers(perm_key(user_id))
    except (RedisError, OSError) as exc:
        logger.warning("权限缓存读取失败，改为查库: %s", type(exc).__name__)
        return None
    if not members:
        return None
    return {m for m in members if m != _EMPTY}


async def set_cached(user_id: int, codes: set[str]) -> None:
    key = perm_key(user_id)
    try:
        async with get_redis().pipeline(transaction=True) as pipe:
            pipe.delete(key)
            pipe.sadd(key, *(codes or {_EMPTY}))
            pipe.expire(key, get_settings().PERM_CACHE_TTL_SECONDS)
            await pipe.execute()
    except (RedisError, OSError) as exc:
        logger.warning("权限缓存写入失败: %s", type(exc).__name__)


async def invalidate(user_ids: Iterable[int]) -> None:
    keys = [perm_key(uid) for uid in set(user_ids)]
    if not keys:
        return
    try:
        await get_redis().delete(*keys)
    except (RedisError, OSError) as exc:
        # 删除失败时旧缓存最多再生效 TTL（5 分钟）
        logger.error(
            "权限缓存失效失败，最多 %s 秒后自然过期: %s", get_settings().PERM_CACHE_TTL_SECONDS, type(exc).__name__
        )
