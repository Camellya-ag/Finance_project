"""业务操作子图的每条分支：直接受理、缺参追问后补齐、同名消歧后继续、产品候选后继续、需要确认后受理、换话题丢弃旧状态；
以及跨轮状态存 Redis（新建 Agent 后仍能接上）、送 LLM 的内容不含真实姓名与手机号、业务异常转 rejected。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import json

import pytest

from app.ai.agents import base as agent_base
from app.ai.agents.operator import OperatorAgent
from app.ai.memory.short_term import meta_key, set_short_term_memory
from app.ai.workflows.operator.nodes import idempotency_key
from app.ai.workflows.operator.state import STATE_FIELD
from app.core.database import get_redis
from tests.operator.conftest import CUST, PHONE, new_sid, txn_count

pytestmark = pytest.mark.db


async def _flow(sid: str) -> dict | None:
    raw = await get_redis().hget(meta_key(sid), STATE_FIELD)
    return json.loads(raw) if raw else None


# -- 直接受理 ---------------------------------------------------------------------
async def test_direct_accept_small_purchase(ow, chat, llm):
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name, amount="5000")
    sid = new_sid()
    r = await chat("advisor1", f"帮张三申购{name}5000元", sid=sid)
    d = r.to_data()
    assert d["status"] == "accepted" and d["intent"] == "申购"
    assert d["action"] == "POST /api/operation/purchase"
    assert d["params"]["customer_name"] == "张*" and d["params"]["amount"] == "5000"
    assert d["params"]["customer_id"] == ow.cid("cust1") and d["params"]["product_id"] == ow.product.id
    assert d["result"]["transaction_no"].startswith("T") and d["result"]["work_order_no"]
    assert d["pending_confirm"] is None and d["code"] is None
    assert "流水号" in d["reply"]
    txns = await ow.ready.txns("cust1")
    assert len(txns) == 1 and txns[0].idempotency_key == idempotency_key(sid, r.turn_no)
    assert await _flow(sid) is None  # 受理后跨轮状态清空
    assert any(t["tool"] == "nl2api" for t in d["tool_calls"])


# -- 缺参追问后补齐 -----------------------------------------------------------------
async def test_missing_amount_asks_then_short_answer_continues(ow, chat, llm):
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name)
    sid = new_sid()
    r1 = (await chat("advisor1", f"帮张三申购{name}", sid=sid)).to_data()
    assert r1["status"] == "need_more_info"
    assert r1["reply"] == "请问申购金额是多少？"
    assert "amount" not in r1["params"]  # 绝不自行补值
    assert await txn_count(ow, "cust1") == 0
    calls_before = len(llm.calls)

    r2 = (await chat("advisor1", "5万", sid=sid)).to_data()
    assert len(llm.calls) == calls_before  # 单独一个数直接补进追问的槽位，不再调 LLM
    assert r2["intent"] == "申购" and r2["status"] == "pending_confirm"
    assert r2["params"]["amount"] == "50000"
    assert "50,000.00" in r2["pending_confirm"]["summary"]
    assert await txn_count(ow, "cust1") == 0  # 没确认不执行


async def test_llm_invented_amount_is_dropped(ow, chat, llm):
    # 原话里没有任何数字，LLM 却填了金额：视为编造，丢弃后追问
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name, amount="10000")
    r = (await chat("advisor1", f"帮张三申购{name}", sid=new_sid())).to_data()
    assert r["status"] == "need_more_info" and r["reply"] == "请问申购金额是多少？"
    assert await txn_count(ow, "cust1") == 0


async def test_missing_customer_and_product_are_asked(ow, chat, llm):
    llm.on("申购点产品", "purchase", amount="5000")
    sid = new_sid()
    r = (await chat("advisor1", "申购点产品，5000元", sid=sid)).to_data()
    assert r["status"] == "need_more_info" and r["reply"] == "请问要为哪位客户办理申购？"
    # 前端指定了客户时直接用（对象级授权仍要过）
    r = (await chat("advisor1", "申购点产品，5000元", sid=new_sid(), customer_id=ow.cid("cust1"))).to_data()
    assert r["status"] == "need_more_info" and r["reply"].startswith("请问要申购哪款产品")


# -- 同名消歧后继续 -----------------------------------------------------------------
async def test_same_name_customers_disambiguate_then_continue(ow, chat, llm):
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name, amount="5000")
    sid = new_sid()
    r1 = (await chat("advisor1", f"帮{ow.twin_name}申购{name}5000元", sid=sid)).to_data()
    assert r1["status"] == "need_disambiguation"
    assert [c["phone_tail"] for c in r1["candidates"]] == ["1111", "2222"]
    assert all(c["name"] == ow.twin_name[0] + "*" * (len(ow.twin_name) - 1) for c in r1["candidates"])
    assert ow.twin_name not in r1["reply"] and "尾号 2222" in r1["reply"]
    assert await txn_count(ow, "twin_a") == 0 and await txn_count(ow, "twin_b") == 0  # 确定前不执行

    r2 = (await chat("advisor1", "尾号2222", sid=sid)).to_data()
    assert r2["status"] == "accepted" and r2["intent"] == "申购"
    assert r2["params"]["customer_id"] == ow.twins[1].id
    assert await txn_count(ow, "twin_b") == 1 and await txn_count(ow, "twin_a") == 0


async def test_disambiguation_unrecognized_reply_keeps_candidates(ow, chat, llm):
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name, amount="5000")
    sid = new_sid()
    await chat("advisor1", f"帮{ow.twin_name}申购{name}5000元", sid=sid)
    r = (await chat("advisor1", "嗯……", sid=sid)).to_data()
    assert r["status"] == "need_disambiguation" and len(r["candidates"]) == 2
    r = (await chat("advisor1", "第一个", sid=sid)).to_data()
    assert r["status"] == "accepted" and r["params"]["customer_id"] == ow.twins[0].id


async def test_same_name_out_of_scope_ones_are_not_candidates(ow, chat, llm):
    # 顾问 2 名下没有这两位同名客户：直接拒绝，不列候选
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name, amount="5000")
    r = (await chat("advisor2", f"帮{ow.twin_name}申购{name}5000元", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 403 and r["candidates"] == []


# -- 产品候选后继续 -----------------------------------------------------------------
async def test_fuzzy_product_lists_candidates_then_continue(ow, chat, llm):
    llm.on("申购", "purchase", customer_name=CUST, product_name=ow.similar_stem, amount="3000")
    sid = new_sid()
    r1 = (await chat("advisor1", f"帮张三申购{ow.similar_stem}3000元", sid=sid)).to_data()
    assert r1["status"] == "need_disambiguation"
    assert [c["product_id"] for c in r1["candidates"]] == [ow.similar[0].id, ow.similar[1].id]
    assert await txn_count(ow, "cust1") == 0

    r2 = (await chat("advisor1", "第二个", sid=sid)).to_data()
    assert r2["status"] == "accepted" and r2["params"]["product_id"] == ow.similar[1].id
    txns = await ow.ready.txns("cust1")
    assert [t.product_id for t in txns] == [ow.similar[1].id]


async def test_product_candidate_by_code(ow, chat, llm):
    llm.on("申购", "purchase", customer_name=CUST, product_name=ow.similar_stem, amount="3000")
    sid = new_sid()
    await chat("advisor1", f"帮张三申购{ow.similar_stem}3000元", sid=sid)
    r = (await chat("advisor1", ow.similar[0].product_code, sid=sid)).to_data()
    assert r["status"] == "accepted" and r["params"]["product_id"] == ow.similar[0].id


# -- 需要确认后说"确认"受理 -----------------------------------------------------------
async def test_pending_confirm_then_confirm_accepts(ow, chat, llm):
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name, amount="20000")
    sid = new_sid()
    r1 = (await chat("advisor1", f"帮张三申购{name}2万元", sid=sid)).to_data()
    assert r1["status"] == "pending_confirm"
    pc = r1["pending_confirm"]
    assert pc["confirm_token"] and pc["expires_at"] and "张*" in pc["summary"]
    assert "确认" in r1["reply"]
    assert await txn_count(ow, "cust1") == 0  # 沉默：不执行

    r2 = (await chat("advisor1", "确认", sid=sid)).to_data()
    assert r2["intent"] == "确认" and r2["status"] == "accepted"
    assert r2["action"] == "POST /api/operation/confirm"
    txns = await ow.ready.txns("cust1")
    assert len(txns) == 1 and str(txns[0].amount) == "20000.00"
    assert txns[0].idempotency_key == "cf:" + pc["confirm_token"]
    assert await _flow(sid) is None


# -- 换话题丢弃旧状态 ---------------------------------------------------------------
async def test_new_intent_discards_pending_slot(ow, chat, llm):
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name)
    llm.on("查一下", "query_product", product_type="债券基金")
    sid = new_sid()
    r1 = (await chat("advisor1", f"帮张三申购{name}", sid=sid)).to_data()
    assert r1["status"] == "need_more_info"
    assert (await _flow(sid))["flow_intent"] == "申购"

    r2 = (await chat("advisor1", "查一下债券基金", sid=sid)).to_data()
    assert r2["intent"] == "产品查询" and r2["status"] == "accepted"
    assert r2["result"]["total"] >= 1 and all(p["product_type"] == "债券基金" for p in r2["result"]["products"])
    assert await _flow(sid) is None

    # 旧的申购不再续上：单独一个数不会被当成申购金额
    r3 = (await chat("advisor1", "5000", sid=sid)).to_data()
    assert r3["intent"] == "clarify" and r3["status"] == "need_more_info"
    assert await txn_count(ow, "cust1") == 0


async def test_switching_to_another_operation_drops_old_params(ow, chat, llm, db_session):
    name = ow.product.product_name
    await ow.ready.holding("cust1", "3000")
    llm.on("申购", "purchase", customer_name=CUST, product_name=name)
    llm.on("赎回", "redeem", customer_name=CUST, product_name=name, shares="1000")
    sid = new_sid()
    await chat("advisor1", f"帮张三申购{name}", sid=sid)
    r = (await chat("advisor1", f"算了，帮张三赎回{name}1000份", sid=sid)).to_data()
    assert r["intent"] == "赎回" and r["status"] == "accepted"
    assert "amount" not in r["params"]


# -- 跨轮状态存 Redis：模拟重启 --------------------------------------------------------
async def test_cross_turn_state_survives_new_agent_instance(ow, chat, llm):
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name)
    sid = new_sid()
    await chat("advisor1", f"帮张三申购{name}", sid=sid, agent=OperatorAgent())

    flow = await _flow(sid)
    assert flow["flow_intent"] == "申购" and flow["awaiting"] == "slot" and flow["missing"] == ["amount"]
    assert flow["customer_id"] == ow.cid("cust1") and flow["product_id"] == ow.product.id
    assert flow["user_id"] == ow.p("advisor1").user_id
    assert await get_redis().ttl(meta_key(sid)) > 0  # 跟会话一样有 TTL

    # 模拟重启：丢掉编译好的图和记忆单例，换一个新的 Agent 实例
    agent_base._COMPILED_GRAPHS.pop(OperatorAgent, None)
    set_short_term_memory(None)
    r = (await chat("advisor1", "8000", sid=sid, agent=OperatorAgent())).to_data()
    assert r["status"] == "accepted" and r["params"]["amount"] == "8000"
    assert await txn_count(ow, "cust1") == 1


async def test_flow_state_of_another_user_is_ignored(ow, chat, llm):
    # 跨轮状态绑定用户：记录里的 user_id 对不上就当没有
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name)
    sid = new_sid()
    await chat("advisor1", f"帮张三申购{name}", sid=sid)
    raw = json.loads(await get_redis().hget(meta_key(sid), STATE_FIELD))
    raw["user_id"] = -1
    await get_redis().hset(meta_key(sid), STATE_FIELD, json.dumps(raw))
    r = (await chat("advisor1", "5000", sid=sid)).to_data()
    assert r["intent"] == "clarify" and await txn_count(ow, "cust1") == 0


# -- 送 LLM 的内容里没有真实姓名、手机号 ------------------------------------------------
async def test_llm_never_sees_real_name_or_phone(ow, chat, llm):
    llm.on("手机号", "update_contact", customer_name=CUST, phone=PHONE)
    llm.on("邮箱", "update_contact", customer_name=CUST, email="zs@example.com")
    sid = new_sid()
    r1 = (await chat("manager1", "把张三的手机号改成13912345678", sid=sid)).to_data()
    assert r1["status"] == "accepted" and r1["intent"] == "信息更新"
    assert r1["result"]["phone"] == "139****5678"  # 还原后写库，返回掩码值
    assert r1["params"]["phone"] == "139****5678" and r1["params"]["customer_name"] == "张*"
    assert ow.ready.world.users["cust1"].phone == "13912345678"

    r2 = (await chat("manager1", "再把张三的邮箱改成 zs@example.com", sid=sid)).to_data()
    assert r2["status"] == "accepted"

    assert len(llm.calls) == 2
    sent = json.dumps(llm.calls, ensure_ascii=False)
    assert "张三" not in sent and "13912345678" not in sent and "13812345678" not in sent
    assert "<CUST_1>" in sent and "<PHONE_1 尾号5678>" in sent


async def test_llm_sees_placeholder_for_pending_customer_in_system_prompt(ow, chat, llm):
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name)
    llm.on("金额改成", "purchase", customer_name=CUST, product_name=name, amount="6000")
    sid = new_sid()
    await chat("advisor1", f"帮张三申购{name}", sid=sid)
    r = (await chat("advisor1", "金额改成6000吧", sid=sid)).to_data()
    assert r["status"] == "accepted" and r["params"]["amount"] == "6000"
    system = llm.calls[-1][0]["content"]
    assert "正在办理「申购」" in system and "<CUST_1>" in system and "张三" not in system


# -- 业务异常转 rejected，带 code ------------------------------------------------------
async def test_service_errors_become_rejected_with_code(ow, chat, llm):
    risky = ow.ready.risky.product_name
    llm.on("高风险", "purchase", customer_name=CUST, product_name=risky, amount="5000")
    r = (await chat("advisor1", f"帮张三申购{risky}5000元，测试高风险", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 1005  # 适当性不通过
    assert r["reply"].startswith("未受理：")

    name = ow.product.product_name
    llm.on("起投", "purchase", customer_name=CUST, product_name=name, amount="500")
    r = (await chat("advisor1", f"帮张三申购{name}500元，低于起投", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 400 and "起投金额" in r["reply"]

    llm.on("赎回", "redeem", customer_name=CUST, product_name=name, shares="100")
    r = (await chat("advisor1", f"帮张三赎回{name}100份", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 400 and "份额不足" in r["reply"]
    assert await txn_count(ow, "cust1") == 0


async def test_unknown_message_gives_menu(ow, chat, llm):
    r = (await chat("advisor1", "今天天气怎么样", sid=new_sid())).to_data()
    assert r["intent"] == "clarify" and r["status"] == "need_more_info"
    assert "申购" in r["reply"] and r["action"] is None and r["params"] == {}
