"""预警列表、详情、处置、模拟报送接口（API 2.8，FR-605，OQ-17、OQ-20）。

- 权限：风控能查和处置、报送；管理员能查不能处置、不能报送；顾问、经理、客户、内部员工一律 403（参数化）。
- 状态机：合法迁移各 1 个（start、confirm、dismiss、report）；非法迁移参数化（已确认再 dismiss、
  未确认就 report 等），一律 400 且状态不变。
- 工单联动：start 待处理→处理中，confirm/dismiss 进待审核（待处理时 assign+submit 两步）；可疑意图不动工单。
- 并发条件更新影响 0 行返回 400；处置后从 risk:alert:pending 移除，工单变化发布 work_order_change。
- 末尾为 FR-601 验收：经 /api/risk/monitor 端到端 10 笔交易，命中与预期一致（蓝黄红三级、命中与不命中）。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest
from sqlalchemy import select, update

from app.model.entities import BizWorkOrder, FinCustomerProfile, FinRiskAlert
from app.service.risk_engine import PENDING_KEY

pytestmark = pytest.mark.db

LIST_URL = "/api/risk/alerts"


def detail_url(alert_id: int) -> str:
    return f"/api/risk/alert/{alert_id}"


def handle_url(alert_id: int) -> str:
    return f"/api/risk/alert/{alert_id}/handle"


# ---------------------------------------------------------------------------
# 权限
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("role", "status"), [("risk", 200), ("admin", 200), ("advisor1", 403), ("manager1", 403), ("cust1", 403), ("analyst", 403)])
async def test_list_roles(client, ready, headers, role, status):
    resp = await client.get(LIST_URL, headers=await headers(role))
    assert resp.status_code == status, resp.text


@pytest.mark.parametrize(("role", "status"), [("risk", 200), ("admin", 200), ("advisor1", 403), ("manager1", 403), ("cust1", 403), ("analyst", 403)])
async def test_detail_roles(client, ready, headers, make_alert, role, status):
    alert, _ = await make_alert()
    resp = await client.get(detail_url(alert.id), headers=await headers(role))
    assert resp.status_code == status, resp.text


@pytest.mark.parametrize(("role", "status"), [("risk", 200), ("admin", 403), ("advisor1", 403), ("manager1", 403), ("cust1", 403), ("analyst", 403)])
async def test_handle_roles(client, ready, headers, make_alert, db_session, role, status):
    alert, _ = await make_alert()
    resp = await client.put(handle_url(alert.id), json={"action": "start"}, headers=await headers(role))
    assert resp.status_code == status, resp.text
    row = await db_session.get(FinRiskAlert, alert.id)
    # 只有风控专员处置成功；其余角色状态不变
    assert row.status == ("处理中" if status == 200 else "未处理")


@pytest.mark.parametrize(("role", "status"), [("risk", 200), ("admin", 403), ("advisor1", 403)])
async def test_report_roles(client, ready, headers, make_alert, db_session, role, status):
    alert, _ = await make_alert(status="已确认")
    resp = await client.put(handle_url(alert.id), json={"action": "report"}, headers=await headers(role))
    assert resp.status_code == status, resp.text
    row = await db_session.get(FinRiskAlert, alert.id)
    assert row.report_status == ("模拟报送" if status == 200 else "未上报")


# ---------------------------------------------------------------------------
# 列表
# ---------------------------------------------------------------------------
async def test_list_filters_and_order(client, ready, headers, make_alert):
    blue, _ = await make_alert(level_db="低")
    red, _ = await make_alert(customer="cust2", level_db="高")
    yellow, _ = await make_alert(level_db="中", status="已确认")
    h = await headers("risk")
    own_ids = {blue.id, red.id, yellow.id}

    async def list_all(**filters):
        items = []
        page = 1
        while True:
            response = await client.get(LIST_URL, params={**filters, "page": page, "page_size": 100}, headers=h)
            assert response.status_code == 200, response.text
            data = response.json()["data"]
            items.extend(data["items"])
            if len(items) >= data["total"] or not data["items"]:
                return items
            page += 1

    items = await list_all()
    ids = [x["alert_id"] for x in items if x["alert_id"] in own_ids]
    assert ids.index(red.id) < ids.index(yellow.id) < ids.index(blue.id)  # 级别从高到低
    item = next(x for x in items if x["alert_id"] == red.id)
    assert item["alert_level"] == "red" and item["rule_ids"] == ["RW-011"]
    assert item["customer"]["customer_name"] == "李*" and "李四" not in str(item)  # 掩码

    by_level = await client.get(LIST_URL, params={"level": "red", "customer_id": ready.cid("cust2")}, headers=h)
    assert [x["alert_id"] for x in by_level.json()["data"]["items"] if x["alert_id"] in own_ids] == [red.id]
    by_status = await client.get(LIST_URL, params={"status": "已确认", "customer_id": ready.cid("cust1")}, headers=h)
    assert [x["alert_id"] for x in by_status.json()["data"]["items"] if x["alert_id"] in own_ids] == [yellow.id]
    by_customer = await client.get(LIST_URL, params={"customer_id": ready.cid("cust2")}, headers=h)
    assert {x["alert_id"] for x in by_customer.json()["data"]["items"]} == {red.id}
    by_source = await list_all(source="规则命中")
    assert {x["alert_id"] for x in by_source if x["alert_id"] in own_ids} == own_ids
    none_hit = await list_all(source="可疑意图")
    assert not {x["alert_id"] for x in none_hit} & own_ids
    by_date = await client.get(LIST_URL, params={"customer_id": ready.cid("cust1"), "date_from": "2020-01-01T00:00:00", "date_to": "2020-01-02T00:00:00"}, headers=h)
    assert by_date.json()["data"]["total"] == 0


# ---------------------------------------------------------------------------
# 详情
# ---------------------------------------------------------------------------
async def test_detail_fields(client, ready, headers, make_alert, add_txn):
    txn = await add_txn(amount="10000", counterparty_region="伊朗", counterparty_account="6222000011112222")
    alert, order = await make_alert(level_db="高")
    alert.transaction_ids = [txn.id]
    resp = await client.get(detail_url(alert.id), headers=await headers("risk"))
    assert resp.status_code == 200, resp.text
    d = resp.json()["data"]
    assert d["alert_no"] == alert.alert_no and d["rule_version"] == "RW-2.1-cfg-test"
    assert d["trigger_detail"]["note"] == "待核查线索"  # OQ-17 口径
    assert d["history_hits"] == [] and d["handle_records"] == []
    assert d["work_order"]["id"] == order.id and d["work_order"]["status"] == "待处理"
    assert d["work_order"]["flow_log"][0]["action"] == "create"
    [t] = d["transactions"]
    assert t["transaction_id"] == txn.id and t["counterparty_account"].endswith("2222")
    assert "6222000011112222" not in str(d)  # 对手方账号掩码
    missing = await client.get(detail_url(999999), headers=await headers("risk"))
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# 处置：合法迁移
# ---------------------------------------------------------------------------
async def test_start_moves_alert_and_order(client, ready, headers, make_alert, db_session, pending_clean, events):
    alert, order = await make_alert()
    await pending_clean.sadd(PENDING_KEY, str(alert.id))
    h = await headers("risk")
    resp = await client.put(handle_url(alert.id), json={"action": "start"}, headers=h)
    assert resp.status_code == 200, resp.text
    d = resp.json()["data"]
    assert (d["status"], d["work_order_status"]) == ("处理中", "处理中")
    assert d["handler_id"] == ready.world.users["risk"].id
    row = await db_session.get(FinRiskAlert, alert.id)
    assert row.status == "处理中" and row.handler_id is not None and row.handle_result is None
    o = await db_session.get(BizWorkOrder, order.id)
    assert o.status == "处理中" and o.handler_id == row.handler_id and o.current_node == "初审"
    assert [e["action"] for e in o.flow_log] == ["create", "assign"]
    assert not await pending_clean.sismember(PENDING_KEY, str(alert.id))
    assert [c.new_status for c in events.of("work_order_change")] == ["处理中"]


async def test_confirm_from_pending_goes_two_steps(client, ready, headers, make_alert, db_session, events):
    alert, order = await make_alert()
    resp = await client.put(handle_url(alert.id), json={"action": "confirm", "handle_result": "经核实为拆分交易"}, headers=await headers("risk"))
    assert resp.status_code == 200, resp.text
    d = resp.json()["data"]
    assert (d["status"], d["work_order_status"]) == ("已确认", "待审核")
    row = await db_session.get(FinRiskAlert, alert.id)
    assert row.handle_result == "经核实为拆分交易" and row.handle_time is not None
    o = await db_session.get(BizWorkOrder, order.id)
    assert o.status == "待审核" and o.current_node == "复核"
    assert [e["action"] for e in o.flow_log] == ["create", "assign", "submit"]
    assert [c.new_status for c in events.of("work_order_change")] == ["待审核"]


async def test_dismiss_after_start_needs_result(client, ready, headers, make_alert, db_session):
    alert, order = await make_alert(status="处理中")
    h = await headers("risk")
    missing = await client.put(handle_url(alert.id), json={"action": "dismiss"}, headers=h)
    assert missing.status_code == 400  # 结论必填
    resp = await client.put(handle_url(alert.id), json={"action": "dismiss", "handle_result": "误报"}, headers=h)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "已排除"
    o = await db_session.get(BizWorkOrder, order.id)
    assert o.status == "待审核"  # 处理中 → 待审核只要 submit 一步，不重复 assign
    assert [e["action"] for e in o.flow_log] == ["create", "assign", "submit"]


async def test_report_after_confirm(client, ready, headers, make_alert, db_session):
    alert, order = await make_alert(status="已确认")
    resp = await client.put(handle_url(alert.id), json={"action": "report"}, headers=await headers("risk"))
    assert resp.status_code == 200, resp.text
    d = resp.json()["data"]
    assert d["report_status"] == "模拟报送" and d["status"] == "已确认"
    o = await db_session.get(BizWorkOrder, order.id)
    assert o.status == "待审核"  # 报送不动工单（已确认的预警工单已在待审核）
    again = await client.put(handle_url(alert.id), json={"action": "report"}, headers=await headers("risk"))
    assert again.status_code == 400  # 重复报送 400
    row = await db_session.get(FinRiskAlert, alert.id)
    assert row.report_status == "模拟报送"


async def test_suspicious_intent_alert_does_not_touch_orders(client, ready, headers, make_alert, db_session, events):
    alert, order = await make_alert(source="可疑意图")
    assert order is None
    resp = await client.put(handle_url(alert.id), json={"action": "confirm", "handle_result": "确为可疑"}, headers=await headers("risk"))
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["work_order_no"] is None
    assert events.of("work_order_change") == []  # 没有工单就不发工单事件
    orders = (await db_session.scalars(select(BizWorkOrder).where(BizWorkOrder.alert_id == alert.id))).all()
    assert orders == []


# ---------------------------------------------------------------------------
# 处置：非法迁移（参数化），一律 400 且状态不变
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("initial", "action"),
    [
        ("已确认", "dismiss"),  # 已确认不能再排除
        ("已确认", "confirm"),  # 已确认不能再确认
        ("已确认", "start"),  # 终态不能回到处理中
        ("已排除", "confirm"),  # 已排除不能再确认
        ("已排除", "start"),
        ("处理中", "start"),  # 重复 start
        ("未处理", "report"),  # 未确认就报送
        ("处理中", "report"),
        ("已排除", "report"),  # 排除的不能报送
    ],
)
async def test_illegal_transitions_400(client, ready, headers, make_alert, db_session, initial, action):
    alert, _ = await make_alert(status=initial)
    resp = await client.put(
        handle_url(alert.id), json={"action": action, "handle_result": "试着操作"}, headers=await headers("risk")
    )
    assert resp.status_code == 400, resp.text
    row = await db_session.get(FinRiskAlert, alert.id)
    assert row.status == initial  # 状态不变


async def test_unknown_action_400(client, ready, headers, make_alert):
    alert, _ = await make_alert()
    resp = await client.put(handle_url(alert.id), json={"action": "restart"}, headers=await headers("risk"))
    assert resp.status_code == 400


async def test_handle_missing_alert_404(client, ready, headers):
    resp = await client.put(handle_url(999999), json={"action": "start"}, headers=await headers("risk"))
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 并发：条件更新影响 0 行返回 400
# ---------------------------------------------------------------------------
async def test_concurrent_update_returns_400(client, ready, headers, make_alert, db_session):
    """服务读完状态后、条件更新前状态被改掉（用 SQL 抢先改）：UPDATE 影响 0 行，回滚返回 400。"""
    alert, _ = await make_alert()

    original_execute = db_session.execute
    flipped = {"done": False}

    async def flip_before_update(statement, *args, **kwargs):
        # 在针对 fin_risk_alert 的 UPDATE 执行前，先把状态改掉，模拟并发请求抢先一步
        if not flipped["done"] and getattr(statement, "table", None) is not None and statement.table.name == "fin_risk_alert":
            flipped["done"] = True
            await original_execute(
                update(FinRiskAlert).where(FinRiskAlert.id == alert.id).values(status="处理中").execution_options(synchronize_session=False)
            )
        return await original_execute(statement, *args, **kwargs)

    import app.service.alert as alert_mod
    from app.core.exceptions import BadRequestError
    from app.core.security.principal import principal_from_user

    db_session.execute = flip_before_update  # type: ignore[method-assign]
    try:
        with pytest.raises(BadRequestError):
            await alert_mod.handle_alert(db_session, principal_from_user(ready.world.users["risk"]), alert_id=alert.id, action="start")
    finally:
        db_session.execute = original_execute  # type: ignore[method-assign]


# ---------------------------------------------------------------------------
# 经 /api/risk/monitor 端到端 10 笔交易，命中与预期一致（FR-601 验收）
# ---------------------------------------------------------------------------
# (覆盖字段, 预期命中规则, 预期级别)；级别为 None 表示无命中。product=True 表示带产品（申购），pep=True 把客户画像改成 PEP
E2E_CASES = [
    ({"amount": "100"}, [], None),  # 1. 小额转账，不命中
    ({"transaction_type": "申购", "direction": None, "product": True, "amount": "500", "counterparty_account": None}, [], None),  # 2. 小额申购
    ({"transaction_type": "申购", "direction": None, "product": True, "amount": "50000", "fund_channel": "现金", "counterparty_account": None}, ["RW-001"], "blue"),  # 3. 大额现金（中风险 1 条 → 蓝）
    ({"amount": "100000", "counterparty_region": "开曼群岛"}, ["RW-020"], "yellow"),  # 4. 离岸中心（中高风险 → 黄）
    ({"transaction_type": "申购", "direction": None, "product": True, "amount": "100000", "timestamp": "2026-12-04T03:00:00+08:00", "counterparty_account": None}, ["RW-008"], "blue"),  # 5. 凌晨大额（低风险 1 条 → 蓝）
    ({"amount": "10000", "counterparty_region": "伊朗"}, ["RW-011"], "red"),  # 6. 制裁名单（高风险 → 红）
    ({"transaction_type": "申购", "direction": None, "product": True, "amount": "50000", "payer_name": "王五", "counterparty_account": None}, ["RW-014"], "yellow"),  # 7. 非本人付款
    ({"amount": "100000", "counterparty_region": "中国大陆"}, [], None),  # 8. 大额但境内正常
    ({"transaction_type": "申购", "direction": None, "product": True, "amount": "49999", "counterparty_account": None}, [], None),  # 9. 标准线减一的单笔本身不命中
    ({"transaction_type": "申购", "direction": None, "product": True, "amount": "200000", "counterparty_account": None, "pep": True}, ["RW-013"], "red"),  # 10. PEP 大额
]


@pytest.mark.parametrize(("override", "expected_rules", "expected_level"), E2E_CASES, ids=[f"case{i}" for i in range(1, 11)])
async def test_monitor_end_to_end_10_transactions(client, ready, headers, events, pending_clean, db_session, override, expected_rules, expected_level):
    override = dict(override)  # 不改动参数表里的共享字典
    if override.pop("pep", False):
        prof = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == ready.cid("cust1")))).one()
        prof.is_pep = True
        await db_session.flush()
    product = override.pop("product", False)
    body = {
        "customer_id": ready.cid("cust1"),
        "transaction_type": override.pop("transaction_type", "转账"),
        "direction": override.pop("direction", "转出"),
        "counterparty_account": override.pop("counterparty_account", "6222000033334444"),
        "timestamp": override.pop("timestamp", "2026-12-04T10:15:00+08:00"),
        "counterparty_name": "某某",
        "counterparty_region": "中国大陆",
        **override,
    }
    if product:
        body["product_id"] = ready.product.id
    body = {k: v for k, v in body.items() if v is not None}
    resp = await client.post("/api/risk/monitor", json=body, headers=await headers("risk"))
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert sorted(x["rule_id"] for x in data["hits"]) == sorted(expected_rules), data["hits"]
    if expected_level is None:
        assert data["alert"] is None
    else:
        assert data["alert"] is not None and data["alert"]["alert_level"] == expected_level
