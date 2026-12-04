# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""画像与风评测试的公共夹具。

- redis_profile_clean：测试前后清掉 15 号库里的 profile:* 键（不碰 0 号库）。
- fake_llm：注入假的 LLM 客户端（set_llm_client），测试不联网。
- add_customer：在 world 之外补造客户（可选是否带画像）。
"""

from __future__ import annotations

import json

import pytest

from app.ai.llm.client import LLMResult, set_llm_client
from app.core.database import get_redis
from app.model.entities import FinCustomerProfile, SysUser, SysUserRole
from tests.conftest import _TEST_HASH


@pytest.fixture
async def redis_profile_clean(redis_clean):
    """在 redis_clean（perm:*）之外，再清理 profile:* 键。"""
    r = get_redis()

    async def _clear():
        keys = [k async for k in r.scan_iter(match="profile:*")]
        if keys:
            await r.delete(*keys)

    await _clear()
    yield r
    await _clear()


class FakeLLM:
    """chat_json 返回固定 JSON 的假客户端。payload 是 dict，按调用顺序可替换。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[list[dict]] = []

    async def chat_json(self, messages, **_kw):
        self.calls.append(list(messages))
        return dict(self.payload), LLMResult(content=json.dumps(self.payload, ensure_ascii=False), model="fake")

    async def chat(self, messages, **_kw):  # 兜底，正常不会被调用
        return LLMResult(content=json.dumps(self.payload, ensure_ascii=False), model="fake")


@pytest.fixture
def fake_llm():
    """注入并还原 LLM 客户端。用法：fake_llm({"tags": [...]}) 返回 FakeLLM。"""
    installed: list[FakeLLM] = []

    def _install(payload: dict) -> FakeLLM:
        client = FakeLLM(payload)
        set_llm_client(client)
        installed.append(client)
        return client

    yield _install
    set_llm_client(None)


@pytest.fixture
async def add_customer(db_session, world):
    """补造客户：add_customer("cust3", advisor="advisor1", manager="manager1", with_profile=True)"""

    async def _add(key: str, *, advisor: str | None = None, manager: str | None = None, with_profile: bool = True, **kw) -> SysUser:
        user = SysUser(
            username=f"t_{key}",
            password_hash=_TEST_HASH,
            user_type="CUSTOMER",
            customer_level="普通",
            real_name=kw.pop("real_name", "补造客户"),
            **kw,
        )
        db_session.add(user)
        await db_session.flush()
        db_session.add(SysUserRole(user_id=user.id, role_id=world.roles["customer"].id))
        if with_profile:
            db_session.add(
                FinCustomerProfile(
                    customer_id=user.id,
                    advisor_id=world.users[advisor].id if advisor else None,
                    manager_id=world.users[manager].id if manager else None,
                )
            )
        await db_session.flush()
        world.users[key] = user
        return user

    return _add


@pytest.fixture
def login_as(client):
    """login_as("advisor1") → 带 Bearer 的请求头"""

    async def _login(key: str) -> dict[str, str]:
        from tests.conftest import login

        return {"Authorization": f"Bearer {await login(client, f't_{key}')}"}

    return _login
