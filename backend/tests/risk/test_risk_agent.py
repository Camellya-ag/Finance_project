"""风控 Agent（FR-605，OQ-39）：查预警、处置预警、可疑上报三个分支；缺预警编号追问；
管理员能进风控对话但处置被拒（骨架授权节点 403）；统一入口 agent_type=risk 可用（不再"尚未上线"）。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest

from app.core.exceptions import ForbiddenError
from app.model.entities import FinRiskAlert
from tests.risk.conftest import new_risk_sid

pytestmark = pytest.mark.db


def script_query_list(llm, **extra):
    payload = {"intent": "查预警", "confidence": 0.92, "clarify_question": "", "alert_id": "", "action": "", "handle_result": "", "customer_id": 0, "date_from": "", "date_to": "", **extra}
    payload.setdefault("level", "red")
    payload.setdefault("status", "")
    payload.setdefault("source", "")
    llm.on("红色预警", **payload)


# ---------------------------------------------------------------------------
# 查预警
# ---------------------------------------------------------------------------
async def test_query_alert_list(chat_risk, risk_llm, make_alert):
    red, _ = await make_alert(level_db="高")
    await make_alert(level_db="低")
    script_query_list(risk_llm, customer_id=red.customer_id)
    r = (await chat_risk("risk", "帮我查一下红色预警", sid=new_risk_sid())).to_data()
    assert r["intent"] == "查预警" and "待核查线索" in r["reply"]
    assert isinstance(r["alerts"], list) and len(r["alerts"]) == 1
    assert r["alerts"][0]["alert_no"] == red.alert_no


async def test_query_alert_detail(chat_risk, risk_llm, make_alert):
    alert, order = await make_alert(level_db="高")
    script_query_list(risk_llm, alert_id=alert.alert_no)
    r = (await chat_risk("risk", f"帮我查一下红色预警 {alert.alert_no} 的详情", sid=new_risk_sid())).to_data()
    assert r["intent"] == "查预警"
    assert isinstance(r["alerts"], dict) and r["alerts"]["alert_no"] == alert.alert_no
    assert r["alerts"]["work_order"]["work_order_no"] == order.work_order_no
    # 回复文本经 mask_text：编号里连续 16 位以上数字按银行卡掩码（全局规则），精确编号看结构化字段
    assert "预警" in r["reply"] and "待核查" not in r["alerts"]["alert_no"]


# ---------------------------------------------------------------------------
# 处置
# ---------------------------------------------------------------------------
async def test_handle_confirm(chat_risk, risk_llm, make_alert, db_session):
    alert, order = await make_alert()
    risk_llm.on("确认", intent="处置预警", confidence=0.95, clarify_question="", alert_id=alert.alert_no, action="confirm", handle_result="经核实为拆分交易", level="", status="", source="", customer_id=0, date_from="", date_to="")
    r = (await chat_risk("risk", f"确认预警 {alert.alert_no}，经核实为拆分交易", sid=new_risk_sid())).to_data()
    assert r["intent"] == "处置预警" and r["handled"]["status"] == "已确认"
    assert r["handled"]["work_order_status"] == "待审核"
    assert "已确认" in r["reply"]
    row = await db_session.get(FinRiskAlert, alert.id)
    assert row.status == "已确认"


async def test_handle_without_alert_id_asks(chat_risk, risk_llm, make_alert):
    risk_llm.on("确认", intent="处置预警", confidence=0.9, clarify_question="", alert_id="", action="confirm", handle_result="可疑", level="", status="", source="", customer_id=0, date_from="", date_to="")
    r = (await chat_risk("risk", "帮我确认这条预警", sid=new_risk_sid())).to_data()
    assert "预警编号" in r["reply"] and "handled" not in r


async def test_handle_missing_result_asks(chat_risk, risk_llm, make_alert):
    alert, _ = await make_alert()
    risk_llm.on("确认", intent="处置预警", confidence=0.9, clarify_question="", alert_id=alert.alert_no, action="confirm", handle_result="", level="", status="", source="", customer_id=0, date_from="", date_to="")
    r = (await chat_risk("risk", f"确认预警 {alert.alert_no}", sid=new_risk_sid())).to_data()
    assert "处置结论" in r["reply"] and "handled" not in r


async def test_report_via_agent(chat_risk, risk_llm, make_alert, db_session):
    alert, _ = await make_alert(status="已确认")
    risk_llm.on("报送", intent="可疑上报", confidence=0.95, clarify_question="", alert_id=alert.alert_no, action="", handle_result="", level="", status="", source="", customer_id=0, date_from="", date_to="")
    r = (await chat_risk("risk", f"报送预警 {alert.alert_no}", sid=new_risk_sid())).to_data()
    assert r["intent"] == "可疑上报" and r["handled"]["report_status"] == "模拟报送"
    assert "模拟报送" in r["reply"]
    row = await db_session.get(FinRiskAlert, alert.id)
    assert row.report_status == "模拟报送"


async def test_report_without_alert_id_asks(chat_risk, risk_llm):
    risk_llm.on("上报", intent="可疑上报", confidence=0.9, clarify_question="", alert_id="", action="", handle_result="", level="", status="", source="", customer_id=0, date_from="", date_to="")
    r = (await chat_risk("risk", "帮我上报一条可疑交易", sid=new_risk_sid())).to_data()
    assert "预警编号" in r["reply"] and "handled" not in r


async def test_report_unconfirmed_alert_is_rejected(chat_risk, risk_llm, make_alert):
    alert, _ = await make_alert()  # 未处理
    risk_llm.on("报送", intent="可疑上报", confidence=0.95, clarify_question="", alert_id=alert.alert_no, action="", handle_result="", level="", status="", source="", customer_id=0, date_from="", date_to="")
    r = (await chat_risk("risk", f"报送预警 {alert.alert_no}", sid=new_risk_sid())).to_data()
    assert "不允许执行该操作" in r["reply"] and "handled" not in r


# ---------------------------------------------------------------------------
# 权限：管理员能进对话、能查，处置被拒（骨架授权节点 403，不到子图）
# ---------------------------------------------------------------------------
async def test_admin_can_query_but_not_handle(chat_risk, risk_llm, make_alert):
    alert, _ = await make_alert(level_db="高")
    script_query_list(risk_llm)
    r = (await chat_risk("admin", "帮我查一下红色预警", sid=new_risk_sid())).to_data()
    assert r["intent"] == "查预警" and isinstance(r["alerts"], list)

    risk_llm.on("确认", intent="处置预警", confidence=0.95, clarify_question="", alert_id=alert.alert_no, action="confirm", handle_result="可疑", level="", status="", source="", customer_id=0, date_from="", date_to="")
    with pytest.raises(ForbiddenError):
        await chat_risk("admin", f"确认这条预警 {alert.alert_no}", sid=new_risk_sid())


async def test_other_roles_cannot_enter(chat_risk, risk_llm):
    # 顾问、经理、客户、内部员工都没有 chat.risk；置信度过阈值走到授权节点时被拒 403
    risk_llm.on("查一下", intent="查预警", confidence=0.92, clarify_question="", alert_id="", action="", handle_result="", level="red", status="", source="", customer_id=0, date_from="", date_to="")
    for key in ("advisor1", "manager1", "cust1", "analyst"):
        with pytest.raises(ForbiddenError):
            await chat_risk(key, "查一下预警", sid=new_risk_sid())


# ---------------------------------------------------------------------------
# 统一入口：risk 已上线
# ---------------------------------------------------------------------------
async def test_unified_entry_risk_online(client, ready, headers, risk_llm, isolated_capabilities, clean_risk_keys):
    script_query_list(risk_llm)
    resp = await client.post(
        "/api/chat",
        json={"agent_type": "risk", "session_id": new_risk_sid(), "message": "帮我查一下红色预警"},
        headers=await headers("risk"),
    )
    assert resp.status_code == 200, resp.text
    d = resp.json()["data"]
    assert d["agent_type"] == "risk" and d["intent"] == "查预警"
    assert "alerts" in d
