"""权限（FR-503、NFR-12、OQ-06）：每种角色对 9 种意图各测 1 次。允许的执行，不允许的 status=rejected、code=403；
客户与管理员没有 chat.operator，在路由层就是 HTTP 403。另测客户经理代办申购、理财顾问发起转账、非名下客户。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest

from app.ai.agents.base import AgentRequest
from app.ai.agents.operator import OperatorAgent
from app.ai.memory.short_term import get_short_term_memory
from app.core.exceptions import ForbiddenError
from tests.conftest import login
from tests.operator.conftest import CARD, CUST, new_sid, txn_count

pytestmark = pytest.mark.db

INTENTS = ("申购", "赎回", "转账", "信息更新", "风评重做", "产品查询", "可疑上报", "工单创建", "工单查询")
ALLOWED = {
    "advisor1": {"申购", "赎回", "风评重做", "产品查询", "工单查询"},
    "manager1": {"转账", "信息更新", "工单创建", "工单查询"},
    "risk": {"可疑上报", "工单查询"},
}


def _script(llm, ow) -> dict[str, str]:
    """每种意图一句指令，返回 意图 → 消息。"""
    name = ow.product.product_name
    llm.on("申购", "purchase", customer_name=CUST, product_name=name, amount="5000")
    llm.on("赎回", "redeem", customer_name=CUST, product_name=name, shares="100")
    llm.on("转账", "transfer", customer_name=CUST, amount="1000", counterparty_account=CARD, counterparty_name="赵六")
    llm.on("邮箱", "update_contact", customer_name=CUST, email="zs@example.com")
    llm.on("风评", "reassess_risk", customer_name=CUST)
    llm.on("查一下", "query_product", product_type="债券基金")
    llm.on("上报", "report_suspicious", alert_id="ALT20261204000041")
    llm.on("投诉", "create_workorder", customer_name=CUST, sub_type="投诉", description="客服态度差")
    llm.on("待办工单", "query_workorder")
    return {
        "申购": f"帮张三申购{name}5000元",
        "赎回": f"帮张三赎回{name}100份",
        "转账": "从张三账户转账1000元到6222020000001234567，户名赵六",
        "信息更新": "把张三的邮箱改成 zs@example.com",
        "风评重做": "给张三发起风评重做",
        "产品查询": "查一下债券基金",
        "可疑上报": "上报预警 ALT20261204000041",
        "工单创建": "张三投诉客服态度差，登记一下",
        "工单查询": "我有什么待办工单",
    }


@pytest.mark.parametrize("role", ["advisor1", "manager1", "risk"])
async def test_role_by_intent_matrix(ow, chat, llm, role):
    await ow.ready.holding("cust1", "1000")
    confirmed_no = await _seed_confirmed_alert(ow)
    messages = _script(llm, ow)
    llm.on("上报", "report_suspicious", alert_id=confirmed_no)  # 盖过 _script 里的占位编号（后登记的优先）
    messages["可疑上报"] = f"上报预警 {confirmed_no}"
    for intent in INTENTS:
        r = (await chat(role, messages[intent], sid=new_sid())).to_data()
        assert r["intent"] == intent, (role, intent, r)
        if intent not in ALLOWED[role]:
            assert (r["status"], r["code"]) == ("rejected", 403), (role, intent, r)
            assert "岗位不能办理" in r["reply"]
        elif intent == "可疑上报":
            # D7 起真实报送：风控专员对已确认的预警报送成功（模拟报送，OQ-17）
            assert r["status"] == "accepted", (role, intent, r)
            assert r["result"]["report_status"] == "模拟报送"
            assert "模拟报送" in r["reply"]
        else:
            assert r["status"] == "accepted", (role, intent, r)
            assert r["result"], (role, intent)


async def _seed_confirmed_alert(ow) -> str:
    """造一条已确认的规则命中预警（报送的前提），返回 alert_no。"""
    import uuid
    from decimal import Decimal

    from app.model.entities import FinRiskAlert
    from app.service.risk_engine import now_bj

    at = now_bj()
    alert = FinRiskAlert(
        alert_no=f"ALT{at:%Y%m%d%H%M%S}{uuid.uuid4().hex[:6]}",
        customer_id=ow.cid("cust1"),
        alert_source="规则命中",
        alert_type="疑似洗钱",
        alert_level="高",
        confidence=Decimal("0.85"),
        trigger_rules=["RW-011"],
        rule_version="RW-2.1-cfg-test",
        trigger_detail=None,
        history_hits=[],
        transaction_ids=[],
        status="已确认",
        report_status="未上报",
        handler_id=ow.ready.world.users["risk"].id,
        handle_result="测试结论",
        handle_time=at,
    )
    ow.db.add(alert)
    await ow.db.flush()
    return alert.alert_no


async def test_report_unconfirmed_alert_is_rejected(ow, chat, llm):
    """未确认的预警不能报送（FR-605）：风控专员也被拒（400），状态不变。"""
    import uuid
    from decimal import Decimal

    from app.model.entities import FinRiskAlert
    from app.service.risk_engine import now_bj

    at = now_bj()
    alert = FinRiskAlert(
        alert_no=f"ALT{at:%Y%m%d%H%M%S}{uuid.uuid4().hex[:6]}",
        customer_id=ow.cid("cust1"),
        alert_source="规则命中",
        alert_type="疑似洗钱",
        alert_level="中",
        confidence=Decimal("0.65"),
        trigger_rules=["RW-001"],
        rule_version="RW-2.1-cfg-test",
        trigger_detail=None,
        history_hits=[],
        transaction_ids=[],
        status="未处理",
        report_status="未上报",
    )
    ow.db.add(alert)
    await ow.db.flush()
    llm.on("上报", "report_suspicious", alert_id=alert.alert_no)
    r = (await chat("risk", f"上报预警 {alert.alert_no}", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 400
    assert r["reply"].startswith("未受理")  # 业务操作的话术模板：未受理 + 原因
    row = await ow.db.get(FinRiskAlert, alert.id)
    assert row.report_status == "未上报"  # 状态不变


async def test_suspicious_report_without_alert_id_asks(ow, chat, llm):
    llm.on("可疑", "report_suspicious")
    r = (await chat("risk", "帮我上报一条可疑交易", sid=new_sid())).to_data()
    assert r["status"] == "need_more_info" and "预警编号" in r["reply"]


async def test_manager_purchase_for_customer_is_rejected(ow, chat, llm):
    _script(llm, ow)
    r = (await chat("manager1", f"帮客户张三申购{ow.product.product_name}5000元", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 403
    assert await txn_count(ow, "cust1") == 0


async def test_advisor_transfer_is_rejected(ow, chat, llm):
    _script(llm, ow)
    r = (await chat("advisor1", "从张三账户转账1000元到6222020000001234567，户名赵六", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 403
    assert await txn_count(ow, "cust1") == 0


async def test_customer_not_under_operator_is_rejected(ow, chat, llm):
    # 李四在顾问 2 名下
    llm.on("申购", "purchase", customer_name=CUST, product_name=ow.product.product_name, amount="5000")
    r = (await chat("advisor1", f"帮李四申购{ow.product.product_name}5000元", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 403 and "李*" in r["reply"] and "李四" not in r["reply"]
    assert await txn_count(ow, "cust2") == 0
    # 用请求里的 customer_id 指定非名下客户同样被拒
    llm.on("这位客户", "purchase", product_name=ow.product.product_name, amount="5000")
    r = (await chat("advisor1", "给这位客户申购5000元", sid=new_sid(), customer_id=ow.cid("cust2"))).to_data()
    assert r["status"] == "rejected" and r["code"] == 403
    # 经理 2 也不能为经理 1 名下的张三登记投诉
    _script(llm, ow)
    r = (await chat("manager2", "张三投诉客服态度差，登记一下", sid=new_sid())).to_data()
    assert r["status"] == "rejected" and r["code"] == 403


async def test_admin_and_customer_cannot_enter_operator_agent(ow, llm):
    # 骨架的授权节点：没有 chat.operator 直接 403（ForbiddenError），不进子图
    for key in ("admin", "cust1"):
        sid = new_sid()
        principal = ow.p(key)
        await get_short_term_memory().ensure_session(sid, principal.user_id, ow.db)
        with pytest.raises(ForbiddenError):
            await OperatorAgent().handle(AgentRequest(session_id=sid, message="帮张三申购5000元", principal=principal), ow.db)
    assert await txn_count(ow, "cust1") == 0


async def test_route_level_403_for_customer_and_admin(ow, client, llm):
    for key in ("cust1", "admin"):
        h = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
        resp = await client.post("/api/chat", json={"agent_type": "operator", "session_id": new_sid(), "message": "帮张三申购5000元"}, headers=h)
        assert resp.status_code == 403, key
    assert llm.calls == []


async def test_http_entry_returns_operator_fields(ow, client, llm):
    llm.on("申购", "purchase", customer_name=CUST, product_name=ow.product.product_name)
    h = {"Authorization": f"Bearer {await login(client, 't_advisor1')}"}
    sid = new_sid()
    body = {"agent_type": "operator", "session_id": sid, "message": f"帮张三申购{ow.product.product_name}"}
    resp = await client.post("/api/chat", json=body, headers=h)
    assert resp.status_code == 200, resp.text
    d = resp.json()["data"]
    assert d["agent_type"] == "operator" and d["status"] == "need_more_info"
    assert d["reply"] == "请问申购金额是多少？"
    for k in ("action", "params", "status", "pending_confirm", "result", "candidates", "code"):
        assert k in d
    resp = await client.post("/api/chat", json={**body, "message": "2万"}, headers=h)
    d = resp.json()["data"]
    assert d["status"] == "pending_confirm" and d["pending_confirm"]["confirm_token"]
    resp = await client.post("/api/chat", json={**body, "message": "确认"}, headers=h)
    assert resp.json()["data"]["status"] == "accepted"
    assert await txn_count(ow, "cust1") == 1
