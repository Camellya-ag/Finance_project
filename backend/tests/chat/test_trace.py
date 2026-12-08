"""调用链路的所有权、脱敏和生命周期。"""

from __future__ import annotations

import json

import pytest

from app.ai.prompts.customer import CLASSIFY_SYSTEM
from app.ai.rag.contract import RetrievalResult
from app.ai.rag.retrieval.retriever import RagRetriever
from app.ai.tracing import TraceRecorder, current_trace, protect_identifiers, restore_identifiers
from app.ai.workflows.analyst_graph import _trace_sql
from app.core.database import get_redis
from app.core.mask import mask_text
from tests.chat.conftest import new_sid, parse_sse

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def _scripts(llm, retriever):
    llm.script({"起投": ("产品咨询", 0.9)})


async def test_trace_after_chat_and_deletion(client, tokens):
    sid = new_sid()
    token = "private-confirm-token"
    response = await client.post(
        "/api/chat/customer",
        json={"session_id": sid, "message": "起投请联系13812345678", "confirm_token": token},
        headers=tokens["cust1"],
    )
    assert response.status_code == 200, response.text
    trace_id = response.json()["data"]["trace_id"]
    redis = get_redis()
    try:
        raw = await redis.get(f"trace:{trace_id}")
        assert raw and "13812345678" not in raw and token not in raw and CLASSIFY_SYSTEM not in raw
        data = json.loads(raw)
        assert data["session_id"] == sid and data["total_ms"] > 0
        assert {"memory", "intent", "llm"} <= {span["kind"] for span in data["spans"]}
        assert (await client.get(f"/api/chat/trace/{trace_id}", headers=tokens["cust1"])).status_code == 200
        assert (await client.get(f"/api/chat/trace/{trace_id}", headers=tokens["cust2"])).status_code == 403
        await client.delete(f"/api/chat/sessions/{sid}", headers=tokens["cust1"])
        assert (await client.get(f"/api/chat/trace/{trace_id}", headers=tokens["cust1"])).status_code == 404
    finally:
        await redis.delete(f"trace:{trace_id}")


def test_identifier_encoding_survives_whole_payload_masking():
    data = {"session_id": "13812345678", "trace_id": "abc13812345678def", "user_id": 13812345678,
            "spans": [{"attrs": {"product_ids": [13812345678], "source_id": 13812345678}}]}
    raw = mask_text(json.dumps(protect_identifiers(data), ensure_ascii=False))
    assert "13812345678" not in raw
    assert restore_identifiers(json.loads(raw)) == data


@pytest.mark.parametrize("number", [13812345678, 6222020200112233445])
async def test_trace_masks_non_identifier_numbers(client, tokens, number):
    sid = new_sid()
    response = await client.post(
        "/api/chat/customer", json={"session_id": sid, "message": "起投"}, headers=tokens["cust1"]
    )
    assert response.status_code == 200
    trace_id = response.json()["data"]["trace_id"]
    redis = get_redis()
    try:
        original = restore_identifiers(json.loads(await redis.get(f"trace:{trace_id}")))
        trace = TraceRecorder(trace_id)
        with trace.span("测试", "node", {"value": number, "source_id": number, "product_ids": [number]}):
            pass
        await trace.save(user_id=original["user_id"], session_id=sid, turn_no=1, agent_type="customer",
                         intent=None, degraded=[], status="success")
        result = await client.get(f"/api/chat/trace/{trace_id}", headers=tokens["cust1"])
        assert result.status_code == 200
        attrs = result.json()["data"]["spans"][0]["attrs"]
        assert attrs["value"] == mask_text(str(number)) and attrs["value"] != str(number)
        assert attrs["source_id"] == number and attrs["product_ids"] == [number]
    finally:
        await redis.delete(f"trace:{trace_id}")


async def test_phone_shaped_session_id_trace_is_readable(client, tokens):
    sid = f"{new_sid()}-13812345678"
    redis = get_redis()
    trace_id = None
    try:
        response = await client.post(
            "/api/chat/customer", json={"session_id": sid, "message": "起投"}, headers=tokens["cust1"]
        )
        assert response.status_code == 200
        trace_id = response.json()["data"]["trace_id"]
        raw = await redis.get(f"trace:{trace_id}")
        assert raw and sid not in raw
        trace_response = await client.get(f"/api/chat/trace/{trace_id}", headers=tokens["cust1"])
        assert trace_response.status_code == 200
        assert trace_response.json()["data"]["session_id"] == mask_text(sid)
        assert "13812345678" not in trace_response.text
    finally:
        if trace_id:
            await redis.delete(f"trace:{trace_id}")
        await redis.delete(f"session:{sid}:meta", f"session:{sid}:messages")


async def test_sse_meta_and_final_use_same_trace(client, tokens):
    response = await client.post(
        "/api/chat/stream", json={"session_id": new_sid(), "message": "起投", "agent_type": "customer"},
        headers=tokens["cust1"],
    )
    assert response.status_code == 200
    events = {kind: json.loads(data) for kind, data in parse_sse(response.text) if kind in {"meta", "final"}}
    trace_id = events["meta"]["trace_id"]
    try:
        assert trace_id and events["final"]["trace_id"] == trace_id
        assert (await client.get(f"/api/chat/trace/{trace_id}", headers=tokens["cust1"])).status_code == 200
    finally:
        await get_redis().delete(f"trace:{trace_id}")


async def test_backup_attempts_are_recorded(client, tokens, llm):
    llm.main.fail = None
    sid = new_sid()
    response = await client.post(
        "/api/chat/customer", json={"session_id": sid, "message": "起投"}, headers=tokens["cust1"]
    )
    assert response.status_code == 200
    trace_id = response.json()["data"]["trace_id"]
    redis = get_redis()
    try:
        data = json.loads(await redis.get(f"trace:{trace_id}"))
        spans = [span for span in data["spans"] if span["kind"] == "llm"]
        assert {span["attrs"]["role"] for span in spans} == {"primary", "backup"}
        assert any(span["status"] == "error" for span in spans if span["attrs"]["role"] == "primary")
    finally:
        await redis.delete(f"trace:{trace_id}")


@pytest.mark.parametrize("degraded", [[], ["embedding"]])
async def test_retrieval_trace_marks_fallback(monkeypatch, degraded):
    from unittest.mock import AsyncMock

    retriever = RagRetriever(None, None)
    monkeypatch.setattr(retriever, "_retrieve", AsyncMock(return_value=RetrievalResult(hits=[], degraded=degraded)))
    trace = TraceRecorder("test")
    token = current_trace.set(trace)
    try:
        await retriever.retrieve("合成问题", collection="product", top_k=3)
    finally:
        current_trace.reset(token)
    span = trace.spans[0]
    assert span["kind"] == "retrieval" and span["attrs"]["keyword_fallback"] is bool(degraded)


def test_sql_trace_hides_literals_and_aliases():
    sql = "SELECT customer_id AS 张三 FROM v_customer WHERE customer_name = '张三' AND customer_id = 13812345678"
    safe = _trace_sql(sql)
    assert safe and "张三" not in safe and "13812345678" not in safe


@pytest.mark.parametrize("aggregate", [False, True])
async def test_sql_guard_records_safe_rejection_type(monkeypatch, aggregate):
    from types import SimpleNamespace

    from app.ai.nl2sql.aggregate_guard import AggregateRejectedError
    from app.ai.nl2sql.guard import SqlRejectedError
    from app.ai.workflows import analyst_graph

    error = (AggregateRejectedError if aggregate else SqlRejectedError)("敏感详情13812345678")

    def reject(*args):
        raise error

    monkeypatch.setattr(analyst_graph, "prepare_sql", reject)
    monkeypatch.setattr(analyst_graph, "audit", lambda *args, **kwargs: None)
    ctx = SimpleNamespace(tool_calls=[], principal=SimpleNamespace(user_id=1, role="risk"),
                          request=SimpleNamespace(trace_id="test"))
    runtime = SimpleNamespace(context=SimpleNamespace(ctx=ctx))
    trace = TraceRecorder("test")
    token = current_trace.set(trace)
    try:
        result = await analyst_graph.guard({"sql": "SELECT 1", "scope": None}, runtime)
    finally:
        current_trace.reset(token)
    assert result == {"guard_rejected": True, "aggregate_rejected": aggregate}
    span = trace.spans[0]
    assert span["status"] == "error" and span["attrs"]["reason_code"] == type(error).__name__
    assert "敏感详情" not in str(span) and "13812345678" not in str(span)


@pytest.mark.parametrize("trace_id", ["missing-trace", "00000000000000000000000000000000"])
async def test_missing_trace(client, tokens, trace_id):
    response = await client.get(f"/api/chat/trace/{trace_id}", headers=tokens["cust1"])
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# 记忆抽取结果的链路补写（OQ-55）：异步任务完成后向已保存的 trace 追加节点
# ---------------------------------------------------------------------------
async def test_append_span_to_trace(redis_clean):
    from app.ai.tracing import TraceRecorder, append_span_to_trace

    redis = get_redis()
    rec = TraceRecorder("appendtest1")
    with rec.span("生成", "node"):
        pass
    await rec.save(
        user_id=1, session_id="s1", turn_no=1, agent_type="customer", intent=None, degraded=[], status="success"
    )

    ok = await append_span_to_trace(
        "appendtest1", "记忆抽取结果", "memory",
        {
            "extracted": 1,
            "applied": 1,
            "rejected": 0,
            "extracted_items": ["product_preference=债券基金（我喜欢买债券基金）"],
        },
    )
    assert ok is True
    raw = await redis.get("trace:appendtest1")
    data = restore_identifiers(json.loads(raw))
    last = data["spans"][-1]
    assert last["name"] == "记忆抽取结果" and last["kind"] == "memory"
    assert last["attrs"]["extracted"] == 1 and last["attrs"]["applied"] == 1
    assert any("债券基金" in item for item in last["attrs"]["extracted_items"])
    assert last["id"] == f"s{len(data['spans'])}"  # 追加在原有序列末尾


async def test_append_span_missing_trace_returns_false(redis_clean):
    from app.ai.tracing import append_span_to_trace

    ok = await append_span_to_trace("no_such_trace_id", "记忆抽取结果", "memory", {"extracted": 0})
    assert ok is False
