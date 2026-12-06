"""SSE：事件顺序、按句缓冲与脱敏、两步 stream_id（API 2.3，FR-805，架构 4.10）。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import select

from app.ai.rag.contract import RetrievalResult
from app.ai.streaming import SentenceBuffer
from app.core.database import get_redis
from app.model.entities import ConversationArchive
from tests.chat.conftest import new_sid, parse_sse

pytestmark = pytest.mark.db

PHONE = "13812345678"
MASKED = "138****5678"


def body(sid: str, message: str = "起投金额是多少", **extra):
    return {"session_id": sid, "message": message, **extra}


@pytest.fixture(autouse=True)
def _scripts(llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9), "我的持仓": ("持仓查询", 0.95), "帮客户申购": ("业务办理", 0.97)})


def deltas(events):
    return [json.loads(d)["text"] for e, d in events if e == "delta"]


# -- 直接流 ---------------------------------------------------------------------
async def test_direct_stream_event_order_and_at_least_two_deltas(client, tokens):
    resp = await client.post("/api/chat/stream", json=body(new_sid(), agent_type="customer"), headers=tokens["cust1"])
    assert resp.status_code == 200
    assert resp.headers["content-type"].replace(" ", "").lower() == "text/event-stream;charset=utf-8"
    ev = parse_sse(resp.content.decode("utf-8"))
    names = [e for e, _ in ev]
    assert names[0] == "meta" and names[-2] == "final" and ev[-1] == (None, "[DONE]")
    assert names.count("delta") >= 2
    assert set(names[1:-2]) == {"delta"}  # meta 之后、final 之前全是 delta
    meta = json.loads(ev[0][1])
    assert meta["intent"] == "产品咨询" and meta["turn_no"] == 1 and meta["confidence"] == 0.9
    final = json.loads(ev[-2][1])
    assert final["source_references"][0]["source"] == "产品手册.txt"
    assert final["pending_confirm"] is None and final["degraded"] == []
    # 所有 delta 拼起来就是最终回复，中文无乱码
    assert "".join(deltas(ev)) == final["reply"]
    assert "根据资料：该产品起投金额为1000元" in final["reply"] and "�" not in final["reply"]


async def test_fixed_text_replies_also_produce_two_deltas(client, tokens, retriever):
    retriever.result = RetrievalResult(hits=[], below_threshold=True)
    resp = await client.post("/api/chat/stream", json=body(new_sid()), headers=tokens["cust1"])
    ev = parse_sse(resp.text)
    assert len(deltas(ev)) >= 2
    assert "".join(deltas(ev)).startswith("抱歉，我暂时无法回答这个问题。")


async def test_phone_split_across_two_chunks_is_masked(client, tokens, llm):
    llm.main.stream_chunks = ["您的联系电话是 13812", "345678，请注意查收。", "后续由客服联系您，祝您生活愉快！"]
    resp = await client.post("/api/chat/stream", json=body(new_sid()), headers=tokens["cust1"])
    ev = parse_sse(resp.text)
    text = "".join(deltas(ev))
    assert MASKED in text and PHONE not in text
    assert PHONE not in resp.text  # 整个响应里都没有明文
    final = json.loads(next(d for e, d in ev if e == "final"))
    assert MASKED in final["reply"] and PHONE not in final["reply"]


async def test_stream_archives_masked_reply(client, tokens, llm, db_session):
    llm.main.stream_chunks = ["电话 13812", "345678。", "谢谢。"]
    sid = new_sid()
    await client.post("/api/chat/stream", json=body(sid), headers=tokens["cust1"])
    rows = (await db_session.scalars(select(ConversationArchive).where(ConversationArchive.session_id == sid))).all()
    assert sorted(r.role for r in rows) == ["assistant", "user"]
    asst = next(r for r in rows if r.role == "assistant")
    assert MASKED in asst.content and PHONE not in asst.content


async def test_stream_llm_failure_emits_error_event_then_done(client, tokens, llm, db_session):
    llm.main.fail = None
    llm.backup.fail = None
    sid = new_sid()
    resp = await client.post("/api/chat/stream", json=body(sid), headers=tokens["cust1"])
    assert resp.status_code == 200
    ev = parse_sse(resp.text)
    assert [e for e, _ in ev] == ["error", None] and ev[-1][1] == "[DONE]"
    err = json.loads(ev[0][1])
    assert err["code"] == 1001 and err["reply"].startswith("抱歉，我暂时无法回答")


async def test_stream_authorization_failure_is_error_event(client, tokens, world):
    # 请求里的 customer_id 越权：进入流之前就拒绝，是普通 HTTP 403（与会话归属一致，不写归档）
    resp = await client.post(
        "/api/chat/stream", json=body(new_sid(), "我的持仓", customer_id=world.users["cust2"].id), headers=tokens["cust1"]
    )
    assert resp.status_code == 403
    # 意图级授权在流里判定：顾问在客服 Agent 里要求申购 → error 事件 403，然后 [DONE]
    resp = await client.post(
        "/api/chat/stream",
        json=body(new_sid(), "帮客户申购1万元", customer_id=world.users["cust1"].id),
        headers=tokens["advisor1"],
    )
    ev = parse_sse(resp.text)
    assert [e for e, _ in ev] == ["error", None]
    assert json.loads(ev[0][1])["code"] == 403


async def test_stream_session_owner_and_not_online_are_plain_http_errors(client, tokens):
    sid = new_sid()
    assert (await client.post("/api/chat/stream", json=body(sid), headers=tokens["cust1"])).status_code == 200
    assert (await client.post("/api/chat/stream", json=body(sid), headers=tokens["cust2"])).status_code == 403
    # D7 起 5 个 Agent 全上线："尚未上线"不再有对象。valid-but-unreachable 的 400 由别的用例覆盖，
    # 这里用消息超长这个仍是纯 HTTP 400 的输入保持原意（SSE 端点的错误是普通 JSON，不是流）。
    r = await client.post("/api/chat/stream", json=body(new_sid(), "x" * 2001), headers=tokens["cust1"])
    assert r.status_code == 400 and "event-stream" not in r.headers.get("content-type", "")
    assert (await client.post("/api/chat/stream", json=body(new_sid()))).status_code == 401


# -- 两步 stream_id --------------------------------------------------------------
async def _start(client, headers, **extra):
    resp = await client.post("/api/chat", json=body(new_sid(), agent_type="customer", stream=True, **extra), headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["stream_id"]


async def test_two_step_flow_happy_path(client, tokens, db_session):
    stream_id = await _start(client, tokens["cust1"])
    key = f"stream:{stream_id}"
    assert 0 < await get_redis().ttl(key) <= 60  # 60 秒 TTL
    resp = await client.get("/api/chat/stream", params={"stream_id": stream_id}, headers=tokens["cust1"])
    assert resp.status_code == 200
    ev = parse_sse(resp.text)
    assert ev[0][0] == "meta" and ev[-1] == (None, "[DONE]") and len(deltas(ev)) >= 2
    assert await get_redis().exists(key) == 0


async def test_two_step_first_step_does_not_call_agent(client, tokens, llm, db_session):
    sid = new_sid()
    resp = await client.post("/api/chat", json=body(sid, agent_type="customer", stream=True), headers=tokens["cust1"])
    assert resp.json()["data"]["stream_id"] and "reply" not in resp.json()["data"]
    assert llm.main.classify_calls == []
    rows = (await db_session.scalars(select(ConversationArchive).where(ConversationArchive.session_id == sid))).all()
    assert rows == []


async def test_stream_id_is_single_use(client, tokens):
    stream_id = await _start(client, tokens["cust1"])
    first = await client.get("/api/chat/stream", params={"stream_id": stream_id}, headers=tokens["cust1"])
    assert first.status_code == 200
    second = await client.get("/api/chat/stream", params={"stream_id": stream_id}, headers=tokens["cust1"])
    assert second.status_code == 404


async def test_stream_id_expires(client, tokens):
    stream_id = await _start(client, tokens["cust1"])
    await get_redis().pexpire(f"stream:{stream_id}", 20)
    await asyncio.sleep(0.1)
    resp = await client.get("/api/chat/stream", params={"stream_id": stream_id}, headers=tokens["cust1"])
    assert resp.status_code == 404
    unknown = await client.get("/api/chat/stream", params={"stream_id": "0" * 32}, headers=tokens["cust1"])
    assert unknown.status_code == 404


async def test_stream_id_bound_to_initiator(client, tokens):
    stream_id = await _start(client, tokens["cust1"])
    other = await client.get("/api/chat/stream", params={"stream_id": stream_id}, headers=tokens["cust2"])
    assert other.status_code == 403
    # 别人拿错了 stream_id 不会烧掉它，发起人仍可使用一次
    mine = await client.get("/api/chat/stream", params={"stream_id": stream_id}, headers=tokens["cust1"])
    assert mine.status_code == 200 and parse_sse(mine.text)[-1] == (None, "[DONE]")


async def test_stream_id_without_token_works_for_native_eventsource(client, tokens, world, db_session):
    stream_id = await _start(client, tokens["cust1"])
    resp = await client.get("/api/chat/stream", params={"stream_id": stream_id})  # 不带 Authorization
    assert resp.status_code == 200 and parse_sse(resp.text)[-1] == (None, "[DONE]")
    row = await db_session.scalar(select(ConversationArchive).where(ConversationArchive.role == "user").order_by(ConversationArchive.id.desc()))
    assert row.user_id == world.users["cust1"].id  # 仍以发起人的身份处理


async def test_stream_id_step_one_applies_same_checks(client, tokens):
    sid = new_sid()
    await client.post("/api/chat/customer", json=body(sid), headers=tokens["cust1"])
    resp = await client.post("/api/chat", json=body(sid, agent_type="customer", stream=True), headers=tokens["cust2"])
    assert resp.status_code == 403
    resp = await client.post("/api/chat", json=body(new_sid(), agent_type="risk", stream=True), headers=tokens["cust1"])
    assert resp.status_code == 403  # D7 起 risk 上线，客户没有 chat.risk：第一步同样做权限校验


# -- SentenceBuffer 单元 ----------------------------------------------------------
def _run(chunks: list[str]) -> list[str]:
    buf = SentenceBuffer()
    out: list[str] = []
    for c in chunks:
        out += buf.feed(c)
    return out + buf.finish()


def test_buffer_holds_back_last_20_chars_and_flushes_on_finish():
    buf = SentenceBuffer()
    text = "第一句话在这里结束。第二句话也在这里结束。第三句"
    pieces = buf.feed(text)
    assert len(pieces) == 1 and len(pieces[0]) == len(text) - 20
    assert text.startswith(pieces[0])
    assert "".join(pieces + buf.finish()) == text


def test_buffer_flushes_when_full_even_without_punctuation():
    buf = SentenceBuffer()
    first = buf.feed("字" * 63)
    assert first == []  # 还没满 64，也没有句末标点
    second = buf.feed("字")
    assert second and len(second[0]) == 64 - 20


@pytest.mark.parametrize("pos", range(1, 40))
def test_phone_never_leaks_for_any_split_position(pos):
    text = "您好，您登记的手机号是13812345678，我们会在工作日联系您。身份证110101199003071234也已记录，请放心。谢谢您的耐心等待！"
    out = "".join(_run([text[:pos], text[pos:]]))
    assert "13812345678" not in out and "110101199003071234" not in out
    assert out.count(MASKED) == 1 and "110***********1234" in out
    assert len(out) == len(text)  # 脱敏不改变长度


def test_phone_split_char_by_char_is_masked():
    text = "手机号13812345678，银行卡6222021234567890123。结束了，谢谢你的耐心等待，祝你有愉快的一天！"
    out = "".join(_run(list(text)))
    assert "13812345678" not in out and "6222021234567890123" not in out
    assert MASKED in out and "***************0123" in out


def test_short_answer_still_yields_two_deltas():
    pieces = _run(["可以的，没问题。"])
    assert len(pieces) == 2 and "".join(pieces) == "可以的，没问题。"
    assert _run([]) == []
