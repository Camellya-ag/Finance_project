"""对话里的二次确认（API 第五节，FR-504，OQ-29）：说"确认"受理；别人在别的会话说"确认"动不了这笔；
同会话发起新操作后旧令牌无效；没有待确认时说"确认"只给提示；超时、带错令牌都不执行。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest

from app.ai.memory.short_term import meta_key
from app.core.database import get_redis
from app.service.confirm_store import ConfirmStore, confirm_key
from tests.operator.conftest import CUST, new_sid, txn_count

pytestmark = pytest.mark.db


def _script(llm, name: str) -> None:
    llm.on("申购", "purchase", customer_name=CUST, product_name=name, amount="20000")
    llm.on("改成3万", "purchase", customer_name=CUST, product_name=name, amount="30000")


async def _pending(chat, llm, ow, sid: str, user: str = "advisor1") -> dict:
    _script(llm, ow.product.product_name)
    r = (await chat(user, f"帮张三申购{ow.product.product_name}2万元", sid=sid)).to_data()
    assert r["status"] == "pending_confirm"
    return r["pending_confirm"]


async def test_say_confirm_accepts(ow, chat, llm):
    sid = new_sid()
    pc = await _pending(chat, llm, ow, sid)
    calls = len(llm.calls)
    r = (await chat("advisor1", "确认。", sid=sid)).to_data()
    assert r["status"] == "accepted" and r["result"]["transaction_no"]
    assert len(llm.calls) == calls  # "确认"不经过 LLM
    assert not await ConfirmStore().exists(pc["confirm_token"])
    assert await txn_count(ow, "cust1") == 1
    # 再说一次"确认"：没有待确认的了，不会重复执行
    r = (await chat("advisor1", "确认", sid=sid)).to_data()
    assert r["status"] == "need_more_info" and "没有待确认" in r["reply"]
    assert await txn_count(ow, "cust1") == 1


async def test_confirm_with_token_in_request_accepts(ow, chat, llm):
    sid = new_sid()
    pc = await _pending(chat, llm, ow, sid)
    r = (await chat("advisor1", "确认办理", sid=sid, confirm_token=pc["confirm_token"])).to_data()
    assert r["status"] == "accepted"
    assert await txn_count(ow, "cust1") == 1


async def test_other_user_in_other_session_cannot_confirm(ow, chat, llm):
    sid = new_sid()
    pc = await _pending(chat, llm, ow, sid)

    other = new_sid()
    r = (await chat("advisor2", "确认", sid=other)).to_data()
    assert r["status"] == "need_more_info" and "没有待确认" in r["reply"]
    r = (await chat("advisor2", "确认", sid=other, confirm_token=pc["confirm_token"])).to_data()
    assert r["status"] == "rejected" and r["code"] == 400
    assert await txn_count(ow, "cust1") == 0
    assert await ConfirmStore().exists(pc["confirm_token"])  # 令牌不受影响

    r = (await chat("advisor1", "确认", sid=sid)).to_data()  # 原经办人在原会话仍可确认
    assert r["status"] == "accepted"
    assert await txn_count(ow, "cust1") == 1


async def test_new_operation_in_same_session_invalidates_old_token(ow, chat, llm):
    sid = new_sid()
    old = await _pending(chat, llm, ow, sid)
    r = (await chat("advisor1", "金额改成3万", sid=sid)).to_data()
    assert r["status"] == "pending_confirm" and r["params"]["amount"] == "30000"
    new = r["pending_confirm"]
    assert new["confirm_token"] != old["confirm_token"]
    assert not await ConfirmStore().exists(old["confirm_token"])  # 参数被改视为未确认
    assert await ConfirmStore().latest_token(sid) == new["confirm_token"]

    r = (await chat("advisor1", "确认", sid=sid)).to_data()
    assert r["status"] == "accepted"
    txns = await ow.ready.txns("cust1")
    assert [str(t.amount) for t in txns] == ["30000.00"]  # 只执行了新的一笔

    r = (await chat("advisor1", "确认", sid=sid, confirm_token=old["confirm_token"])).to_data()
    assert r["status"] == "rejected" and r["code"] == 400 and "失效" in r["reply"]
    assert await txn_count(ow, "cust1") == 1


async def test_old_token_rejected_while_newer_one_pending(ow, chat, llm):
    sid = new_sid()
    old = await _pending(chat, llm, ow, sid)
    await chat("advisor1", "金额改成3万", sid=sid)
    r = (await chat("advisor1", "确认", sid=sid, confirm_token=old["confirm_token"])).to_data()
    assert r["status"] == "rejected" and r["code"] == 400
    assert await txn_count(ow, "cust1") == 0


async def test_topic_switch_then_confirm_does_not_execute(ow, chat, llm):
    sid = new_sid()
    pc = await _pending(chat, llm, ow, sid)
    llm.on("查一下", "query_product", keyword=ow.product.product_code)
    assert (await chat("advisor1", "查一下这款产品", sid=sid)).to_data()["status"] == "accepted"
    r = (await chat("advisor1", "确认", sid=sid)).to_data()
    assert r["status"] == "need_more_info"
    r = (await chat("advisor1", "确认", sid=sid, confirm_token=pc["confirm_token"])).to_data()
    assert r["status"] == "rejected" and r["code"] == 400
    assert await txn_count(ow, "cust1") == 0


async def test_confirm_without_pending_gives_hint(ow, chat, llm):
    r = (await chat("advisor1", "确认", sid=new_sid())).to_data()
    assert r["intent"] == "确认" and r["status"] == "need_more_info"
    assert r["reply"] == "当前没有待确认的操作，请先说明要办理的业务。"
    assert r["result"] is None and llm.calls == []
    assert await txn_count(ow, "cust1") == 0


async def test_cancel_revokes_pending_then_confirm_does_nothing(ow, chat, llm):
    """2026-12-06 补：说"取消"作废待确认令牌、清空状态；之后说"确认"或带旧令牌都不执行。"""
    sid = new_sid()
    pc = await _pending(chat, llm, ow, sid)
    calls = len(llm.calls)
    r = (await chat("advisor1", "取消", sid=sid)).to_data()
    assert r["intent"] == "取消" and r["status"] == "need_more_info" and r["reply"] == "已取消，本次没有办理任何业务。"
    assert r["action"] is None and r["pending_confirm"] is None
    assert len(llm.calls) == calls  # "取消"不经过 LLM
    assert not await ConfirmStore().exists(pc["confirm_token"])
    assert await ConfirmStore().latest_token(sid) is None
    r = (await chat("advisor1", "确认", sid=sid)).to_data()
    assert r["status"] == "need_more_info" and "没有待确认" in r["reply"]
    r = (await chat("advisor1", "确认", sid=sid, confirm_token=pc["confirm_token"])).to_data()
    assert r["status"] == "rejected" and r["code"] == 400
    assert await txn_count(ow, "cust1") == 0


async def test_cancel_cannot_revoke_someone_elses_token(ow, world, chat, llm):
    sid = new_sid()
    pc = await _pending(chat, llm, ow, sid)
    assert not await ConfirmStore().revoke(pc["confirm_token"], world.users["advisor2"].id)
    assert await ConfirmStore().exists(pc["confirm_token"])  # 别人作废不了
    r = (await chat("advisor2", "取消", sid=new_sid())).to_data()
    assert r["reply"] == "当前没有正在办理的业务，不需要取消。"
    assert await ConfirmStore().exists(pc["confirm_token"])


async def test_expired_confirmation_is_not_executed(ow, chat, llm):
    sid = new_sid()
    pc = await _pending(chat, llm, ow, sid)
    await get_redis().delete(confirm_key(pc["confirm_token"]))  # 模拟 5 分钟 TTL 到期
    r = (await chat("advisor1", "确认", sid=sid)).to_data()
    assert r["status"] == "rejected" and r["code"] == 400 and "失效" in r["reply"]
    assert await txn_count(ow, "cust1") == 0


async def test_silence_does_not_execute(ow, chat, llm):
    sid = new_sid()
    await _pending(chat, llm, ow, sid)
    # 不回复确认，过了一会儿说了句别的（认不出）：仍然只是等确认，不执行
    r = (await chat("advisor1", "嗯", sid=sid)).to_data()
    assert r["status"] == "need_more_info"
    assert await txn_count(ow, "cust1") == 0
    assert await get_redis().hget(meta_key(sid), "pending_confirm_token")
