"""会话管理接口及归属校验。"""

from __future__ import annotations

import pytest

from tests.chat.conftest import new_sid

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def _scripts(llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})


async def test_session_lifecycle(client, tokens):
    sid = new_sid()
    body = {"session_id": sid, "message": "起投金额是多少"}
    assert (await client.post("/api/chat/customer", json=body, headers=tokens["cust1"])).status_code == 200
    response = await client.get("/api/chat/sessions?agent_type=customer", headers=tokens["cust1"])
    assert response.status_code == 200
    item = next(item for item in response.json()["data"]["items"] if item["session_id"] == sid)
    assert item["title"] == body["message"] and item["turn_count"] == 1
    response = await client.patch(f"/api/chat/sessions/{sid}", json={"title": " 新标题 "}, headers=tokens["cust1"])
    assert response.status_code == 200 and response.json()["data"]["title"] == "新标题"
    assert (await client.delete(f"/api/chat/sessions/{sid}", headers=tokens["cust1"])).status_code == 200
    response = await client.get("/api/chat/sessions", headers=tokens["cust1"])
    assert sid not in [item["session_id"] for item in response.json()["data"]["items"]]
    assert (await client.get(f"/api/chat/session/{sid}/history", headers=tokens["cust1"])).status_code == 404
    assert (await client.post("/api/chat/customer", json=body, headers=tokens["cust1"])).status_code == 404


async def test_session_id_case_uses_one_session_and_turn_sequence(client, tokens):
    sid = new_sid().upper()
    body = {"session_id": sid, "message": "起投"}
    first = await client.post("/api/chat/customer", json=body, headers=tokens["cust1"])
    second = await client.post("/api/chat/customer", json={**body, "session_id": sid.lower()}, headers=tokens["cust1"])
    assert first.status_code == second.status_code == 200
    assert first.json()["data"]["session_id"] == second.json()["data"]["session_id"] == sid.lower()
    assert (first.json()["data"]["turn_no"], second.json()["data"]["turn_no"]) == (1, 2)
    history = await client.get(f"/api/chat/session/{sid}/history", headers=tokens["cust1"])
    assert history.status_code == 200 and history.json()["data"]["total"] == 4


@pytest.mark.parametrize("path,extra", [
    ("/api/chat", {"agent_type": "customer"}),
    ("/api/chat/customer", {}),
    ("/api/chat/stream", {"agent_type": "customer"}),
])
async def test_deleted_session_rejects_all_entries(client, tokens, path, extra):
    sid = new_sid()
    body = {"session_id": sid, "message": "起投"}
    await client.post("/api/chat/customer", json=body, headers=tokens["cust1"])
    await client.delete(f"/api/chat/sessions/{sid}", headers=tokens["cust1"])
    response = await client.post(path, json={**body, **extra}, headers=tokens["cust1"])
    assert response.status_code == 404 and response.json()["message"] == "会话已删除"


async def test_two_step_stream_rechecks_deleted_session(client, tokens):
    sid = new_sid()
    body = {"session_id": sid, "message": "起投"}
    await client.post("/api/chat/customer", json=body, headers=tokens["cust1"])
    started = await client.post(
        "/api/chat", json={**body, "agent_type": "customer", "stream": True}, headers=tokens["cust1"]
    )
    assert started.status_code == 200
    stream_id = started.json()["data"]["stream_id"]
    await client.delete(f"/api/chat/sessions/{sid}", headers=tokens["cust1"])
    response = await client.get(f"/api/chat/stream?stream_id={stream_id}", headers=tokens["cust1"])
    assert response.status_code == 404


@pytest.mark.parametrize("title", ["", "   ", "字" * 51])
async def test_invalid_title(client, tokens, title):
    sid = new_sid()
    await client.post("/api/chat/customer", json={"session_id": sid, "message": "起投"}, headers=tokens["cust1"])
    response = await client.patch(f"/api/chat/sessions/{sid}", json={"title": title}, headers=tokens["cust1"])
    assert response.status_code == 400


@pytest.mark.parametrize("method", ["patch", "delete"])
async def test_session_owner_and_missing(client, tokens, method):
    sid = new_sid()
    await client.post("/api/chat/customer", json={"session_id": sid, "message": "起投"}, headers=tokens["cust1"])
    kwargs = {"json": {"title": "标题"}} if method == "patch" else {}
    request = getattr(client, method)
    assert (await request(f"/api/chat/sessions/{sid}", headers=tokens["cust2"], **kwargs)).status_code == 403
    assert (await request(f"/api/chat/sessions/{new_sid()}", headers=tokens["cust1"], **kwargs)).status_code == 404
