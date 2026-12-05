"""数据分析 Agent 与接口（FR-301、FR-304、FR-306，API 2.2、2.3）。

LLM 全部打桩（FakeAnalystTransport）；SQL 在真实只读库上执行，只查已提交的产品种子数据，
或者查 world 造的客户（只读账号看不到回滚事务里的行，结果为空，正好用来验证改写后的 SQL 文本）。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import json

import pytest

from app.ai.nl2sql.catalog import INTENT_VIEWS, VIEW_DDL
from tests.nl2sql.conftest import body, new_sid, parse_sse

pytestmark = pytest.mark.db

CROSS_150 = "SELECT a.product_id, b.product_name FROM v_product a CROSS JOIN v_product b ORDER BY a.product_id, b.product_id LIMIT 150"


def data_of(resp) -> dict:
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["code"] == 200, payload
    return payload["data"]


# ---------------------------------------------------------------------------
# 权限：客户 403；四类员工可用
# ---------------------------------------------------------------------------
async def test_customer_gets_403_on_every_analyst_entry(client, tokens, fake_llm):
    h = tokens["cust1"]
    assert (await client.post("/api/chat/analyst", json=body(new_sid()), headers=h)).status_code == 403
    assert (await client.post("/api/chat", json=body(new_sid(), agent_type="analyst"), headers=h)).status_code == 403
    assert (await client.post("/api/chat/stream", json=body(new_sid(), agent_type="analyst"), headers=h)).status_code == 403
    two_step = await client.post("/api/chat", json=body(new_sid(), agent_type="analyst", stream=True), headers=h)
    assert two_step.status_code == 403
    assert fake_llm.classify_calls == [] and fake_llm.generate_calls == []  # 没进 Agent


async def test_unauthenticated_gets_401(client, fake_llm):
    assert (await client.post("/api/chat/analyst", json=body(new_sid()))).status_code == 401


@pytest.mark.parametrize("who", ["advisor1", "manager1", "risk", "admin"])
async def test_staff_can_use_analyst(client, tokens, fake_llm, who):
    data = data_of(await client.post("/api/chat/analyst", json=body(new_sid()), headers=tokens[who]))
    assert data["agent_type"] == "analyst"
    assert data["intent"] == "产品统计"


# ---------------------------------------------------------------------------
# 返回结构、意图注入、解读只给前 10 行（FR-301、FR-304）
# ---------------------------------------------------------------------------
async def test_reply_has_sql_query_result_and_reply(client, tokens, fake_llm):
    data = data_of(await client.post("/api/chat/analyst", json=body(new_sid()), headers=tokens["advisor1"]))
    assert data["sql"].startswith("SELECT product_name, product_type, expected_return FROM v_product")
    assert data["sql"].endswith("LIMIT 101")
    qr = data["query_result"]
    assert set(qr) == {"columns", "rows", "total_rows", "truncated"}
    assert qr["columns"] == ["product_name", "product_type", "expected_return"]
    assert qr["total_rows"] == len(qr["rows"]) > 0
    assert data["reply"] == fake_llm.interpret
    assert [t["tool"] for t in data["tool_calls"]] == ["nl2sql", "sql_guard", "sql_executor"]
    assert all(t["status"] == "success" for t in data["tool_calls"])


@pytest.mark.parametrize("intent", list(INTENT_VIEWS))
async def test_each_intent_injects_only_its_views_and_few_shots(client, tokens, fake_llm, intent):
    fake_llm.intents["问题"] = (intent, 0.95)
    fake_llm.sqls["问题"] = "SELECT COUNT(*) AS n FROM v_product"
    data_of(await client.post("/api/chat/analyst", json=body(new_sid(), f"{intent}的问题"), headers=tokens["risk"]))
    system = fake_llm.generate_calls[-1][0]["content"]
    injected = [v for v in VIEW_DDL if f"CREATE VIEW {v} " in system]
    assert injected == [v for v in VIEW_DDL if v in INTENT_VIEWS[intent]]
    assert 1 <= len(injected) <= 3
    assert 3 <= system.count("问：") <= 5


async def test_interpretation_gets_at_most_10_rows_plus_total(client, tokens, fake_llm):
    fake_llm.sqls["截断"] = CROSS_150
    data = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "看看截断"), headers=tokens["risk"]))
    qr = data["query_result"]
    if qr["total_rows"] < 100:
        pytest.skip("产品种子数据不足，造不出 150 行")
    assert len(qr["rows"]) == 100 and qr["truncated"] is True
    sent = fake_llm.interpret_calls[-1][0]["content"]
    table = sent.split("【查询结果】\n", 1)[1].splitlines()
    data_lines = [line for line in table[1:] if " | " in line]
    assert len(data_lines) == 10
    assert "共 100 行" in sent and "已截断" in sent


async def test_empty_result_returns_fixed_text_without_interpretation(client, tokens, fake_llm):
    fake_llm.sqls["没有"] = "SELECT product_name FROM v_product WHERE product_name = '不存在的产品'"
    data = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "没有的产品"), headers=tokens["risk"]))
    assert data["query_result"]["rows"] == [] and data["query_result"]["total_rows"] == 0
    assert "没有查到" in data["reply"]
    assert fake_llm.interpret_calls == []


# ---------------------------------------------------------------------------
# 安全：guard 拒绝、写操作意图、行范围、指定客户
# ---------------------------------------------------------------------------
async def test_dangerous_generated_sql_is_rejected_not_executed(client, tokens, fake_llm):
    for sql in ("DROP TABLE v_product", "SELECT * FROM v_product; DELETE FROM v_holdings", "SELECT * FROM wealth.sys_user"):
        fake_llm.sqls["危险"] = sql
        data = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "危险操作"), headers=tokens["admin"]))
        assert data["reply"] == "不允许执行该操作"
        assert data["rejected"] is True and data["query_result"] is None
        assert [t["tool"] for t in data["tool_calls"]] == ["nl2sql", "sql_guard"]
        assert data["tool_calls"][-1]["status"] == "error"


async def test_write_intent_is_forbidden(client, tokens, fake_llm):
    fake_llm.intents["删除"] = ("写操作", 0.95)
    resp = await client.post("/api/chat/analyst", json=body(new_sid(), "删除张三的交易记录"), headers=tokens["advisor1"])
    assert resp.status_code == 403
    assert resp.json()["message"] == "不允许执行该操作"
    assert fake_llm.generate_calls == []


async def test_advisor_sql_is_scoped_to_own_customers(client, tokens, fake_llm, world):
    fake_llm.intents["客户"] = ("客户统计", 0.9)
    fake_llm.sqls["客户"] = "SELECT customer_id, customer_name FROM v_customer"
    u = world.users
    data = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "列出所有客户"), headers=tokens["advisor1"]))
    assert f"WHERE customer_id IN ({u['cust1'].id})" in data["sql"]
    assert str(u["cust2"].id) not in data["sql"]
    data2 = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "列出所有客户"), headers=tokens["advisor2"]))
    assert f"WHERE customer_id IN ({u['cust2'].id})" in data2["sql"]
    risk = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "列出所有客户"), headers=tokens["risk"]))
    assert "IN (" not in risk["sql"]


async def test_customer_id_of_other_advisor_is_403_and_own_narrows_scope(client, tokens, fake_llm, world):
    fake_llm.intents["持仓"] = ("持仓", 0.9)
    fake_llm.sqls["持仓"] = "SELECT * FROM v_holdings"
    u = world.users
    other = await client.post("/api/chat/analyst", json=body(new_sid(), "他的持仓", customer_id=u["cust2"].id), headers=tokens["advisor1"])
    assert other.status_code == 403
    own = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "他的持仓", customer_id=u["cust1"].id), headers=tokens["advisor1"]))
    assert f"customer_id IN ({u['cust1'].id})" in own["sql"]
    risk = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "他的持仓", customer_id=u["cust2"].id), headers=tokens["risk"]))
    assert f"customer_id IN ({u['cust2'].id})" in risk["sql"]  # 风控指定客户时也只收窄到该客户


async def test_advisor_cannot_query_risk_alerts(client, tokens, fake_llm):
    fake_llm.sqls["预警"] = "SELECT alert_no FROM v_risk_alert"
    adv = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "预警有哪些"), headers=tokens["advisor1"]))
    assert adv["reply"] == "不允许执行该操作"
    risk = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "预警有哪些"), headers=tokens["risk"]))
    assert risk["query_result"] is not None


async def test_customer_names_are_placeholders_for_llm_and_restored_into_sql(client, tokens, fake_llm, world):
    fake_llm.intents["<CUST_1>"] = ("持仓", 0.9)  # LLM 只看得到占位符
    fake_llm.sqls["<CUST_1>"] = (
        "SELECT p.product_name FROM v_holdings h JOIN v_customer c ON h.customer_id = c.customer_id "
        "JOIN v_product p ON h.product_id = p.product_id WHERE c.customer_name = '<CUST_1>'"
    )
    data = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "张三持有哪些产品"), headers=tokens["advisor1"]))
    sent = [m["content"] for call in fake_llm.classify_calls + fake_llm.generate_calls for m in call]
    assert not any("张三" in s for s in sent)
    assert any("<CUST_1>" in s for s in sent)
    assert "c.customer_name = '张三'" in data["sql"]


# ---------------------------------------------------------------------------
# 执行出错修正一次；缓存命中
# ---------------------------------------------------------------------------
async def test_execution_error_is_repaired_once(client, tokens, fake_llm):
    fake_llm.sqls["执行出错"] = "SELECT product_name FROM v_product LIMIT 3"
    fake_llm.sqls["修正"] = "SELECT no_such_col FROM v_product"
    data = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "需要修正"), headers=tokens["risk"]))
    assert data["sql"] == "SELECT product_name FROM v_product LIMIT 3"
    assert [t["status"] for t in data["tool_calls"]] == ["success", "success", "error", "success", "success", "success"]


async def test_repeat_question_hits_cache_and_other_role_misses(client, tokens, fake_llm):
    first = data_of(await client.post("/api/chat/analyst", json=body(new_sid()), headers=tokens["risk"]))
    again = data_of(await client.post("/api/chat/analyst", json=body(new_sid()), headers=tokens["risk"]))
    other = data_of(await client.post("/api/chat/analyst", json=body(new_sid()), headers=tokens["admin"]))
    assert first["cached"] is False and again["cached"] is True and other["cached"] is False
    assert again["query_result"] == first["query_result"]


# ---------------------------------------------------------------------------
# SSE 与两步流
# ---------------------------------------------------------------------------
async def test_sse_final_event_has_sql_and_query_result(client, tokens, fake_llm):
    resp = await client.post("/api/chat/stream", json=body(new_sid(), agent_type="analyst"), headers=tokens["manager1"])
    events = parse_sse(resp.text)
    kinds = [e for e, _ in events]
    assert kinds[0] == "meta" and "delta" in kinds and kinds[-2:] == ["final", None]
    final = json.loads(events[-2][1])
    assert final["agent_type"] == "analyst"
    assert final["sql"].startswith("SELECT") and final["query_result"]["columns"]
    deltas = "".join(json.loads(d)["text"] for e, d in events if e == "delta")
    assert deltas == final["reply"] == fake_llm.interpret


async def test_two_step_stream(client, tokens, fake_llm):
    started = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), stream=True), headers=tokens["admin"]))
    resp = await client.get(f"/api/chat/stream?stream_id={started['stream_id']}", headers=tokens["admin"])
    events = parse_sse(resp.text)
    final = json.loads(next(d for e, d in events if e == "final"))
    assert final["agent_type"] == "analyst" and final["query_result"] is not None


async def test_customer_names_in_result_rows_are_masked_for_interpretation(client, tokens, fake_llm):
    # 别名故意不叫 customer_name：按取值识别客户姓名，不靠列名
    fake_llm.intents["名单"] = ("客户统计", 0.9)
    fake_llm.sqls["名单"] = "SELECT customer_name AS kehu, risk_level_code FROM v_customer ORDER BY customer_id LIMIT 5"
    data = data_of(await client.post("/api/chat/analyst", json=body(new_sid(), "客户名单"), headers=tokens["risk"]))
    names = [r[0] for r in data["query_result"]["rows"] if r[0]]
    if not names:
        pytest.skip("没有已提交的种子客户")
    sent = fake_llm.interpret_calls[-1][0]["content"]
    assert not any(n in sent for n in names)
    assert "<CUST_1>" in sent
    assert data["query_result"]["rows"][0][0] == names[0]  # 展示给员工的结果不掩姓名（OQ-16）
