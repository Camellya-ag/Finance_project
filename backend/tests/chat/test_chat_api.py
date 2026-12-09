"""对话接口（API 2.2）：路由、校验、会话归属、user_id 核对、历史、1001。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from app.ai.agents.customer import FALLBACK_TEXT
from app.core.database import get_redis
from app.core.security import perm_cache
from app.model.entities import ConversationArchive, SysPermission, SysRolePermission
from tests.chat.conftest import new_sid

pytestmark = pytest.mark.db


def body(sid: str, message: str = "起投金额是多少", **extra):
    return {"session_id": sid, "message": message, **extra}


@pytest.fixture(autouse=True)
def _scripts(llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9), "我的持仓": ("持仓查询", 0.95), "帮客户申购": ("业务办理", 0.97)})


async def test_unified_entry_routes_customer_agent(client, tokens, llm):
    resp = await client.post("/api/chat", json=body(new_sid(), agent_type="customer"), headers=tokens["cust1"])
    assert resp.status_code == 200, resp.text
    j = resp.json()
    assert j["code"] == 200 and j["trace_id"]
    d = j["data"]
    assert d["agent_type"] == "customer" and d["turn_no"] == 1
    assert d["intent"] == "产品咨询" and d["confidence"] == 0.9
    assert d["reply"] and d["source_references"][0]["source"] == "产品手册.txt"
    assert set(d["source_references"][0]) == {
        "source", "title", "source_id", "score", "doc_key", "version", "access_scope",
    }
    assert d["tool_calls"][0]["tool"] == "rag_search" and d["degraded"] == []
    assert d["sources"] == d["source_references"] and d["fallback"] is False
    assert isinstance(d["suggestions"], list)


async def test_customer_alias_needs_no_agent_type(client, tokens):
    resp = await client.post("/api/chat/customer", json=body(new_sid()), headers=tokens["cust1"])
    assert resp.status_code == 200 and resp.json()["data"]["agent_type"] == "customer"


async def test_auth_required(client, world):
    resp = await client.post("/api/chat/customer", json=body(new_sid()))
    assert resp.status_code == 401


async def test_validation_errors_are_400(client, tokens):
    h = tokens["cust1"]
    assert (await client.post("/api/chat", json=body(new_sid()), headers=h)).status_code == 400  # 缺 agent_type
    bad = [
        body(new_sid(), agent_type="nope"),
        body(new_sid(), "x" * 2001, agent_type="customer"),
        body(new_sid(), "   ", agent_type="customer"),
        body("../../etc", agent_type="customer"),
        body("a:b", agent_type="customer"),
        {"agent_type": "customer", "message": "hi"},
    ]
    for b in bad:
        resp = await client.post("/api/chat", json=b, headers=h)
        assert resp.status_code == 400, b
        assert resp.json()["code"] == 400
    ok2000 = await client.post("/api/chat", json=body(new_sid(), "起" * 2000, agent_type="customer"), headers=h)
    assert ok2000.status_code == 200


async def test_all_five_agents_online(client, tokens):
    # D7 起 risk 上线，5 个 Agent 全部可用：统一入口不再返回"该 Agent 尚未上线"（400）。
    # 原"未上线返回 400"用例的对象已不存在，这里验证 5 个 agent_type 都不被路由层拦下。
    for agent_type in ("risk", "customer", "advisor", "analyst", "operator"):
        resp = await client.post("/api/chat", json=body(new_sid(), agent_type=agent_type), headers=tokens["admin"])
        assert resp.json().get("message") != "该 Agent 尚未上线", agent_type


async def test_special_characters_and_sql_injection_text_are_safe(client, tokens, db_session):
    sid = new_sid()
    evil = "'; DROP TABLE conversation_archive; -- <script>alert(1)</script> 起投"
    resp = await client.post("/api/chat/customer", json=body(sid, evil), headers=tokens["cust1"])
    assert resp.status_code == 200
    row = await db_session.scalar(
        select(ConversationArchive).where(ConversationArchive.session_id == sid, ConversationArchive.role == "user")
    )
    assert row.content == evil  # 原样保存（脱敏后），不拼进任何查询


# -- 会话归属与 user_id ---------------------------------------------------------
async def test_session_first_use_binds_owner_others_get_403(client, tokens, db_session, world):
    sid = new_sid()
    assert (await client.post("/api/chat/customer", json=body(sid), headers=tokens["cust1"])).status_code == 200
    resp = await client.post("/api/chat/customer", json=body(sid, "我是别人"), headers=tokens["cust2"])
    assert resp.status_code == 403 and resp.json()["code"] == 403
    again = await client.post("/api/chat/customer", json=body(sid, "再问一次"), headers=tokens["cust1"])
    assert again.status_code == 200 and again.json()["data"]["turn_no"] == 2
    # 被拒的请求没有写进别人的会话
    rows = (await db_session.scalars(select(ConversationArchive).where(ConversationArchive.session_id == sid))).all()
    assert {r.user_id for r in rows} == {world.users["cust1"].id}
    # 顾问也不能用客户的会话
    assert (await client.post("/api/chat/customer", json=body(sid), headers=tokens["advisor1"])).status_code == 403


async def test_session_owner_still_enforced_after_redis_keys_expire(client, tokens):
    sid = new_sid()
    await client.post("/api/chat/customer", json=body(sid), headers=tokens["cust1"])
    await get_redis().delete(f"session:{sid}:meta", f"session:{sid}:messages")
    assert (await client.post("/api/chat/customer", json=body(sid), headers=tokens["cust2"])).status_code == 403
    again = await client.post("/api/chat/customer", json=body(sid), headers=tokens["cust1"])
    assert again.status_code == 200 and again.json()["data"]["turn_no"] == 2  # 轮次号不与归档冲突


async def test_user_id_must_match_token(client, tokens, world):
    me = world.users["cust1"].id
    resp = await client.post("/api/chat/customer", json=body(new_sid(), user_id=str(me + 999)), headers=tokens["cust1"])
    assert resp.status_code == 403
    assert (await client.post("/api/chat/customer", json=body(new_sid(), user_id=str(me)), headers=tokens["cust1"])).status_code == 200
    assert (await client.post("/api/chat/customer", json=body(new_sid(), user_id=me), headers=tokens["cust1"])).status_code == 200


async def test_chat_customer_permission_is_checked(client, tokens, db_session, world):
    """去掉客户角色的 chat.customer 授权后，进入客服对话被 403。"""
    perm = await db_session.scalar(select(SysPermission).where(SysPermission.code == "chat.customer"))
    role = world.roles["customer"]
    await db_session.execute(
        delete(SysRolePermission).where(SysRolePermission.role_id == role.id, SysRolePermission.permission_id == perm.id)
    )
    await db_session.flush()
    await perm_cache.invalidate([world.users["cust1"].id])
    resp = await client.post("/api/chat/customer", json=body(new_sid()), headers=tokens["cust1"])
    assert resp.status_code == 403


# -- FR-109 / 能力上限（HTTP）----------------------------------------------------
async def test_customer_cannot_read_other_customers_holdings_over_http(client, tokens, world):
    other = world.users["cust2"].id
    resp = await client.post("/api/chat/customer", json=body(new_sid(), "我的持仓", customer_id=other), headers=tokens["cust1"])
    assert resp.status_code == 403
    own = await client.post("/api/chat/customer", json=body(new_sid(), "我的持仓"), headers=tokens["cust1"])
    assert own.status_code == 200 and own.json()["data"]["intent"] == "持仓查询"


async def test_staff_write_request_via_customer_agent_is_403(client, tokens, world):
    resp = await client.post(
        "/api/chat/customer",
        json=body(new_sid(), "帮客户申购1万元", customer_id=world.users["cust1"].id),
        headers=tokens["advisor1"],
    )
    assert resp.status_code == 403


async def test_staff_object_level_scope_over_http(client, tokens, world):
    mine = world.users["cust1"].id
    theirs = world.users["cust2"].id
    ok = await client.post("/api/chat/customer", json=body(new_sid(), "我的持仓", customer_id=mine), headers=tokens["advisor1"])
    assert ok.status_code == 200
    no = await client.post("/api/chat/customer", json=body(new_sid(), "我的持仓", customer_id=theirs), headers=tokens["advisor1"])
    assert no.status_code == 403


async def test_bad_customer_id_rejected_before_archive(client, tokens, world, db_session):
    """不存在的客户 404、非名下客户 403，都在进入 Agent 之前，不留归档行（2026-12-05 出过 2 行孤儿归档）。"""
    from sqlalchemy import func, select

    from app.model.entities import ConversationArchive

    missing_sid, theirs_sid = new_sid(), new_sid()
    missing = await client.post(
        "/api/chat/customer", json=body(missing_sid, "我的持仓", customer_id=999_999_999), headers=tokens["advisor1"]
    )
    assert missing.status_code == 404
    theirs = world.users["cust2"].id
    denied = await client.post(
        "/api/chat/customer", json=body(theirs_sid, "我的持仓", customer_id=theirs), headers=tokens["advisor1"]
    )
    assert denied.status_code == 403
    n = await db_session.scalar(
        select(func.count()).select_from(ConversationArchive).where(
            ConversationArchive.session_id.in_([missing_sid, theirs_sid])
        )
    )
    assert n == 0


# -- 1001 -----------------------------------------------------------------------
async def test_llm_down_returns_1001_with_fallback_reply(client, tokens, llm, db_session):
    llm.main.fail = None
    llm.backup.fail = None
    sid = new_sid()
    resp = await client.post("/api/chat/customer", json=body(sid), headers=tokens["cust1"])
    assert resp.status_code == 200  # 业务码，HTTP 200
    j = resp.json()
    assert j["code"] == 1001
    assert j["data"]["reply"] == FALLBACK_TEXT
    rows = (await db_session.scalars(select(ConversationArchive).where(ConversationArchive.session_id == sid))).all()
    assert sorted(r.role for r in rows) == ["assistant", "user"]


# -- 历史 -----------------------------------------------------------------------
async def test_history_owner_only_with_404_and_403(client, tokens):
    sid = new_sid()
    for q in ("起投多少", "再问一个起投"):
        await client.post("/api/chat/customer", json=body(sid, q + " 手机13812345678"), headers=tokens["cust1"])
    resp = await client.get(f"/api/chat/session/{sid}/history", headers=tokens["cust1"])
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["total"] == 4 and data["page"] == 1
    items = data["items"]
    assert [(i["turn_no"], i["role"]) for i in items] == [(1, "user"), (1, "assistant"), (2, "user"), (2, "assistant")]
    assert items[0]["agent_type"] == "customer" and items[1]["intent"] == "产品咨询"
    assert "13812345678" not in items[0]["content"] and "138****5678" in items[0]["content"]  # 归档脱敏版
    assert items[0]["create_time"].endswith("+08:00")
    assert (await client.get(f"/api/chat/session/{sid}/history", headers=tokens["cust2"])).status_code == 403
    assert (await client.get(f"/api/chat/session/{sid}/history", headers=tokens["admin"])).status_code == 403
    assert (await client.get(f"/api/chat/session/{new_sid()}/history", headers=tokens["cust1"])).status_code == 404
    page2 = await client.get(f"/api/chat/session/{sid}/history", params={"page": 2, "page_size": 3}, headers=tokens["cust1"])
    assert [i["turn_no"] for i in page2.json()["data"]["items"]] == [2]
    assert (await client.get(f"/api/chat/session/{sid}/history")).status_code == 401


async def test_history_survives_redis_expiry(client, tokens):
    sid = new_sid()
    await client.post("/api/chat/customer", json=body(sid), headers=tokens["cust1"])
    await get_redis().delete(f"session:{sid}:meta", f"session:{sid}:messages")
    resp = await client.get(f"/api/chat/session/{sid}/history", headers=tokens["cust1"])
    assert resp.status_code == 200 and resp.json()["data"]["total"] == 2


async def test_redis_keys_written_and_ttl_set(client, tokens):
    sid = new_sid()
    await client.post("/api/chat/customer", json=body(sid), headers=tokens["cust1"])
    r = get_redis()
    assert await r.llen(f"session:{sid}:messages") == 2
    meta = await r.hgetall(f"session:{sid}:meta")
    assert set(meta) == {"owner", "created_at", "turn_no"} and meta["turn_no"] == "1"
    assert 1700 < await r.ttl(f"session:{sid}:messages") <= 1800
