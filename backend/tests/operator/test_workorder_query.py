"""工单查询意图（2026-12-08 新增）：未指定状态默认查待办（待处理、处理中、待审核），
可见范围与 GET /api/workorder/list 一致（顾问、经理看名下客户的工单和指派给自己的；风控专员只看可疑交易上报）。
回复是 Markdown 表格，客户姓名已掩码。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from app.model.entities import BizWorkOrder, FinRiskAlert
from app.service import workorder_states as st
from app.service.risk_engine import now_bj
from tests.operator.conftest import new_sid

pytestmark = pytest.mark.db


async def _seed_alert(ow, customer_key: str) -> FinRiskAlert:
    """可疑交易上报工单必须关联预警（ck_wo_alert）：先造一条预警。"""
    alert = FinRiskAlert(
        alert_no=f"ALT{now_bj():%Y%m%d%H%M%S}{uuid.uuid4().hex[:6]}",
        customer_id=ow.cid(customer_key),
        alert_source="规则命中",
        alert_type="疑似洗钱",
        alert_level="中",
        confidence=Decimal("0.65"),
        trigger_rules=["RW-001"],
        rule_version="RW-test",
        trigger_detail=None,
        history_hits=[],
        transaction_ids=[],
        status="未处理",
        report_status="未上报",
    )
    ow.db.add(alert)
    await ow.db.flush()
    return alert


async def _seed_order(ow, *, customer_key: str, order_type: str, status: str, handler_id: int | None = None, submitter: str = "advisor1") -> BizWorkOrder:
    alert_id = None
    if order_type == "可疑交易上报":
        alert_id = (await _seed_alert(ow, customer_key)).id
    order = BizWorkOrder(
        work_order_no=st.new_work_order_no(),
        order_type=order_type,
        customer_id=ow.cid(customer_key),
        submitter_id=ow.p(submitter).user_id,
        handler_id=handler_id,
        priority="普通",
        status=status,
        current_node="初审" if status in ("待处理", "处理中") else "复核",
        biz_content=None,
        flow_log=[st.flow_entry(None, status, ow.p(submitter).user_id, "create")],
        alert_id=alert_id,
    )
    ow.db.add(order)
    await ow.db.flush()
    return order


async def test_query_defaults_to_open_orders(ow, chat, llm):
    open_order = await _seed_order(ow, customer_key="cust1", order_type="投诉建议", status="处理中", handler_id=ow.p("advisor1").user_id)
    await _seed_order(ow, customer_key="cust1", order_type="投诉建议", status="已完成")
    llm.on("待办工单", "query_workorder")
    r = (await chat("advisor1", "我有什么待办工单", sid=new_sid())).to_data()
    assert r["intent"] == "工单查询" and r["status"] == "accepted"
    assert r["action"] == "GET /api/workorder/list"
    assert r["result"]["total"] == 1
    nos = [o["work_order_no"] for o in r["result"]["orders"]]
    assert nos == [open_order.work_order_no]
    assert "| 工单号 |" in r["reply"] and open_order.work_order_no[-8:] in r["reply"]
    assert "投诉建议" in r["reply"]
    assert ow.ready.world.users["cust1"].real_name not in r["reply"]  # 姓名掩码


async def test_query_empty_when_no_open_orders_real(ow, chat, llm):
    llm.on("待办工单", "query_workorder")
    r = (await chat("advisor1", "我有什么待办工单", sid=new_sid())).to_data()
    assert r["status"] == "accepted"
    assert r["result"]["total"] == 0 and r["result"]["orders"] == []
    assert r["reply"] == "您当前没有待办工单。"


async def test_query_with_status_filter(ow, chat, llm):
    await _seed_order(ow, customer_key="cust1", order_type="投诉建议", status="已完成")
    await _seed_order(ow, customer_key="cust1", order_type="投诉建议", status="待处理")
    llm.on("已完成", "query_workorder", status="已完成")
    r = (await chat("advisor1", "查一下已完成的工单", sid=new_sid())).to_data()
    assert r["status"] == "accepted" and r["result"]["total"] == 1
    assert all(o["status"] == "已完成" for o in r["result"]["orders"])


async def test_risk_officer_sees_only_alert_orders(ow, chat, llm):
    # 风控专员看全部可疑交易上报（不限名下）；其他类型看不到
    await _seed_order(ow, customer_key="cust1", order_type="投诉建议", status="待处理")
    alert_order = await _seed_order(ow, customer_key="cust1", order_type="可疑交易上报", status="待处理", submitter="risk")
    llm.on("待办工单", "query_workorder")
    r = (await chat("risk", "我有什么待办工单", sid=new_sid())).to_data()
    assert r["status"] == "accepted"
    nos = [o["work_order_no"] for o in r["result"]["orders"]]
    assert alert_order.work_order_no in nos
    assert all(o["order_type"] == "可疑交易上报" for o in r["result"]["orders"])


async def test_advisor_cannot_see_other_customers_orders(ow, chat, llm):
    # cust2 在顾问 2 名下，顾问 1 查不到它的工单
    order = await _seed_order(ow, customer_key="cust2", order_type="投诉建议", status="待处理", submitter="advisor2")
    llm.on("待办工单", "query_workorder")
    r = (await chat("advisor1", "我有什么待办工单", sid=new_sid())).to_data()
    assert r["status"] == "accepted"
    nos = [o["work_order_no"] for o in r["result"]["orders"]]
    assert order.work_order_no not in nos
