"""记忆与置信度测试的公共夹具。

Redis 用 15 号库（tests/conftest.py 已设置），只清理本组测试写的键：
- session:mem-*:messages / :meta（短期记忆演示）
- profile:909xxx（中期记忆演示用的测试客户画像缓存）
- admin:recalc_confidence:lock（重算锁）
- knowledge:version:t-*（长期记忆演示上传的测试文档版本指针）
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import uuid

import pytest

from app.core.database import get_redis


def new_sid() -> str:
    return f"mem-{uuid.uuid4().hex[:16]}"


@pytest.fixture
async def memory_redis():
    """清理本组测试在 15 号库写的键（前后各一次）。"""
    r = get_redis()

    async def _clear():
        keys = []
        for pattern in ("session:mem-*", "profile:909*", "admin:recalc_confidence:lock", "knowledge:version:t-*"):
            keys.extend([k async for k in r.scan_iter(match=pattern)])
        if keys:
            await r.delete(*set(keys))

    await _clear()
    yield r
    await _clear()
