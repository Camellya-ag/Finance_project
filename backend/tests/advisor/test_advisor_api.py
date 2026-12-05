"""投顾对话接口（API 2.2、权限矩阵）：/api/chat/advisor 别名与统一入口、角色与名下客户的 403、非流式与 SSE。

用 world 夹具在回滚的事务里造用户：advisor1 的名下客户是 cust1，advisor2 的是 cust2。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from sqlalchemy import update

from app.model.entities import FinCustomerProfile, SysUser
from app.service.suitability import today_bj
from tests.advisor.conftest import new_sid
from tests.chat.conftest import parse_sse

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def _scripts(llm, retriever):
    llm.script({"推荐": ("产品推荐", 0.92), "持仓集中": ("持仓分析", 0.93), "共同持仓": ("对比分析", 0.9)})


@pytest.fixture
async def tokens(client, world, redis_clean):
    from tests.conftest import login

    out = {}
    for key in ("cust1", "cust2", "advisor1", "advisor2", "manager1", "risk", "admin"):
        out[key] = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
    return out


@pytest.fixture
async def cust1_c1(db_session, world):
    """给 cust1 一份有效的 C1 画像，使推荐可以进行。"""
    cust = world.users["cust1"]
    await db_session.execute(update(SysUser).where(SysUser.id == cust.id).values(birth_date=date(1975, 5, 5)))
    await db_session.execute(
        update(FinCustomerProfile)
        .where(FinCustomerProfile.customer_id == cust.id)
        .values(
            risk_level="保守型",
            risk_level_code="C1",
            assessment_valid_until=today_bj() + timedelta(days=300),
            annual_income=120000,
            total_assets=500000,
        )
    )
    return cust


def body(sid: str, message: str = "帮客户推荐几款产品", **extra):
    return {"session_id": sid, "message": message, **extra}


# -- 路由与角色 -----------------------------------------------------------------------
async def test_advisor_alias_and_unified_entry_work_for_own_customer(client, tokens, world, cust1_c1):
    cid = world.users["cust1"].id
    r = await client.post("/api/chat/advisor", json=body(new_sid(), customer_id=cid), headers=tokens["advisor1"])
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["agent_type"] == "advisor" and d["intent"] == "产品推荐" and d["turn_no"] == 1
    assert d["recommendations"] and {x["risk_level"] for x in d["recommendations"]} == {"R1"}
    assert {"recommendations", "reasoning", "risk_alert_notice", "tool_calls", "degraded", "suggestions"} <= set(d)

    r = await client.post(
        "/api/chat", json=body(new_sid(), agent_type="advisor", customer_id=cid), headers=tokens["advisor1"]
    )
    assert r.status_code == 200 and r.json()["data"]["agent_type"] == "advisor"


async def test_customer_and_manager_roles_get_403(client, tokens, world):
    cid = world.users["cust1"].id
    for who in ("cust1", "manager1"):
        r = await client.post("/api/chat/advisor", json=body(new_sid(), customer_id=cid), headers=tokens[who])
        assert r.status_code == 403, who
        r = await client.post("/api/chat", json=body(new_sid(), agent_type="advisor"), headers=tokens[who])
        assert r.status_code == 403, who
        r = await client.post("/api/chat/stream", json=body(new_sid(), agent_type="advisor"), headers=tokens[who])
        assert r.status_code == 403, who


async def test_advisor_cannot_ask_about_another_advisors_customer(client, tokens, world):
    other = world.users["cust2"].id
    r = await client.post("/api/chat/advisor", json=body(new_sid(), customer_id=other), headers=tokens["advisor1"])
    assert r.status_code == 403
    r = await client.post("/api/chat/advisor", json=body(new_sid(), customer_id=other), headers=tokens["advisor2"])
    assert r.status_code == 200  # 对照：名下客户可以


async def test_risk_officer_and_admin_may_view_any_customer(client, tokens, world, cust1_c1):
    cid = world.users["cust1"].id
    for who in ("risk", "admin"):
        r = await client.post("/api/chat/advisor", json=body(new_sid(), customer_id=cid), headers=tokens[who])
        assert r.status_code == 200 and r.json()["data"]["recommendations"], who


async def test_unauthenticated_is_401(client):
    assert (await client.post("/api/chat/advisor", json=body(new_sid()))).status_code == 401


async def test_missing_assessment_returns_chat_reply_not_recommendation(client, tokens, world):
    r = await client.post(
        "/api/chat/advisor", json=body(new_sid(), customer_id=world.users["cust1"].id), headers=tokens["advisor1"]
    )
    d = r.json()["data"]
    assert r.status_code == 200 and d["recommendations"] == [] and d["reason_code"] == "ASSESSMENT_MISSING"
    assert "风险测评" in d["reply"]


# -- SSE ----------------------------------------------------------------------------
async def test_direct_sse_stream_ends_with_final_and_done(client, tokens, world, cust1_c1):
    r = await client.post(
        "/api/chat/stream",
        json=body(new_sid(), agent_type="advisor", customer_id=world.users["cust1"].id),
        headers=tokens["advisor1"],
    )
    assert r.status_code == 200
    events = parse_sse(r.text)
    kinds = [e for e, _ in events]
    assert kinds[0] == "meta" and "delta" in kinds and kinds[-2:] == ["final", None]
    assert events[-1][1] == "[DONE]"
    final = json.loads(next(d for e, d in events if e == "final"))
    assert final["agent_type"] == "advisor" and final["recommendations"]
    assert {x["risk_level"] for x in final["recommendations"]} == {"R1"}


async def test_two_step_stream_id_flow(client, tokens, world, cust1_c1):
    sid = new_sid()
    r = await client.post(
        "/api/chat",
        json=body(sid, agent_type="advisor", customer_id=world.users["cust1"].id, stream=True),
        headers=tokens["advisor1"],
    )
    stream_id = r.json()["data"]["stream_id"]
    r2 = await client.get("/api/chat/stream", params={"stream_id": stream_id}, headers=tokens["advisor1"])
    assert r2.status_code == 200
    assert any(e == "final" for e, _ in parse_sse(r2.text))
    # 他人带着别人的 stream_id：403，发起人的还能用的话在这里不再测（已被消费）


async def test_sse_for_unowned_customer_is_403_before_streaming(client, tokens, world):
    r = await client.post(
        "/api/chat/stream",
        json=body(new_sid(), agent_type="advisor", customer_id=world.users["cust2"].id),
        headers=tokens["advisor1"],
    )
    # 对象级授权在 Agent 里（意图分类之后），流已开始：以 error 事件告知，不会有 final
    events = parse_sse(r.text)
    assert not any(e == "final" for e, _ in events)
    if r.status_code == 200:
        err = json.loads(next(d for e, d in events if e == "error"))
        assert err["code"] == 403
    else:
        assert r.status_code == 403
