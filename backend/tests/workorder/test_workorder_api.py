"""工单接口与状态机（FR-606、API 2.9）：7 条合法迁移、非法迁移、操作人、创建、列表范围、事件发布。

ruff: noqa: E501
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.core.database import get_redis
from app.model.entities import BizWorkOrder

pytestmark = pytest.mark.db

CHANNEL = "event:work_order_change"


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
async def _flow_of(db_session, order_id: int) -> tuple[str, list]:
    order = await db_session.get(BizWorkOrder, order_id)
    return order.status, list(order.flow_log or [])


async def _put(client, headers, order_id: int, action: str, **kw):
    body = {"action": action, **kw}
    return await client.put(f"/api/workorder/{order_id}", json=body, headers=headers)


async def _next_message(pubsub):
    async for msg in pubsub.listen():
        if msg["type"] == "message":
            return json.loads(msg["data"])


# ---------------------------------------------------------------------------
# 创建
# ---------------------------------------------------------------------------
async def test_create_complaint_by_manager(client, world, login_as, db_session):
    h = await login_as("manager1")
    resp = await client.post(
        "/api/workorder",
        json={
            "order_type": "投诉建议",
            "customer_id": world.users["cust1"].id,
            "priority": "紧急",
            "biz_content": {"内容": "服务态度差"},
        },
        headers=h,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    order = await db_session.get(BizWorkOrder, data["id"])
    assert order.status == "待处理"
    assert order.submitter_id == world.users["manager1"].id
    # 创建写第一条 flow_log：from 为 None、action 为 create
    assert len(order.flow_log) == 1
    entry = order.flow_log[0]
    assert entry["from"] is None and entry["to"] == "待处理" and entry["action"] == "create"
    assert entry["by"] == world.users["manager1"].id


async def test_create_reassess_by_advisor(client, world, login_as):
    h = await login_as("advisor1")
    resp = await client.post(
        "/api/workorder",
        json={"order_type": "风评重做", "customer_id": world.users["cust1"].id, "biz_content": {"原因": "等级过期"}},
        headers=h,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "待处理"


async def test_create_complaint_by_advisor_forbidden(client, world, login_as):
    h = await login_as("advisor1")
    resp = await client.post(
        "/api/workorder",
        json={"order_type": "投诉建议", "customer_id": world.users["cust1"].id},
        headers=h,
    )
    assert resp.status_code == 403, resp.text


async def test_create_reassess_by_manager_forbidden(client, world, login_as):
    h = await login_as("manager1")
    resp = await client.post(
        "/api/workorder",
        json={"order_type": "风评重做", "customer_id": world.users["cust1"].id},
        headers=h,
    )
    assert resp.status_code == 403, resp.text


async def test_create_not_own_customer_forbidden(client, world, login_as):
    # cust2 属于 advisor2/manager2，advisor1 建风评重做 → 403
    h = await login_as("advisor1")
    resp = await client.post(
        "/api/workorder",
        json={"order_type": "风评重做", "customer_id": world.users["cust2"].id},
        headers=h,
    )
    assert resp.status_code == 403, resp.text


@pytest.mark.parametrize("order_type", ["产品申购", "产品赎回", "资金转账", "信息变更", "可疑交易上报"])
async def test_create_business_or_alert_type_400(client, world, login_as, order_type):
    h = await login_as("manager1")
    resp = await client.post(
        "/api/workorder",
        json={"order_type": order_type, "customer_id": world.users["cust1"].id},
        headers=h,
    )
    assert resp.status_code == 400, resp.text


async def test_create_by_customer_forbidden(client, world, login_as):
    h = await login_as("cust1")
    resp = await client.post(
        "/api/workorder",
        json={"order_type": "投诉建议", "customer_id": world.users["cust1"].id},
        headers=h,
    )
    assert resp.status_code == 403, resp.text


# ---------------------------------------------------------------------------
# 7 条合法迁移
# ---------------------------------------------------------------------------
async def test_transition_assign(client, world, login_as, make_order, db_session):
    order = await make_order(status="待处理")
    h = await login_as("admin")
    resp = await _put(client, h, order.id, "assign", handler_id=world.users["advisor1"].id, note="派给顾问")
    assert resp.status_code == 200, resp.text
    status, flow = await _flow_of(db_session, order.id)
    assert status == "处理中"
    assert flow[-1]["action"] == "assign" and flow[-1]["from"] == "待处理" and flow[-1]["to"] == "处理中"
    order = await db_session.get(BizWorkOrder, order.id)
    assert order.handler_id == world.users["advisor1"].id
    assert order.current_node == "初审"


async def test_transition_submit(client, world, login_as, make_order, db_session):
    order = await make_order(status="处理中", handler="advisor1")
    h = await login_as("advisor1")
    resp = await _put(client, h, order.id, "submit")
    assert resp.status_code == 200, resp.text
    status, flow = await _flow_of(db_session, order.id)
    assert status == "待审核"
    assert flow[-1]["action"] == "submit"
    order = await db_session.get(BizWorkOrder, order.id)
    assert order.current_node == "复核"


async def test_transition_request_info(client, world, login_as, make_order, db_session):
    order = await make_order(status="处理中", handler="advisor1")
    h = await login_as("advisor1")
    resp = await _put(client, h, order.id, "request_info", note="请补充材料")
    assert resp.status_code == 200, resp.text
    status, flow = await _flow_of(db_session, order.id)
    assert status == "处理中"  # 状态不变，只追加留痕
    assert flow[-1]["action"] == "request_info" and flow[-1]["note"] == "请补充材料"


async def test_transition_approve(client, world, login_as, make_order, db_session):
    order = await make_order(status="待审核", handler="advisor1", current_node="复核")
    h = await login_as("admin")
    resp = await _put(client, h, order.id, "approve")
    assert resp.status_code == 200, resp.text
    order = await db_session.get(BizWorkOrder, order.id)
    assert order.status == "已完成"
    assert order.current_node == "完成"
    assert order.reviewer_id == world.users["admin"].id
    assert order.flow_log[-1]["action"] == "approve"


async def test_transition_reject(client, world, login_as, make_order, db_session):
    order = await make_order(status="待审核", handler="advisor1", current_node="复核")
    h = await login_as("admin")
    resp = await _put(client, h, order.id, "reject", note="材料不全")
    assert resp.status_code == 200, resp.text
    order = await db_session.get(BizWorkOrder, order.id)
    assert order.status == "已驳回"
    assert order.reviewer_id == world.users["admin"].id
    assert order.flow_log[-1]["action"] == "reject"


async def test_transition_send_back(client, world, login_as, make_order, db_session):
    order = await make_order(status="待审核", handler="advisor1", current_node="复核")
    h = await login_as("admin")
    resp = await _put(client, h, order.id, "send_back")
    assert resp.status_code == 200, resp.text
    order = await db_session.get(BizWorkOrder, order.id)
    assert order.status == "处理中"
    assert order.current_node == "初审"
    assert order.handler_id == world.users["advisor1"].id  # 退回给原处理人


async def test_transition_resubmit(client, world, login_as, make_order, db_session):
    order = await make_order(status="已驳回", handler="advisor1", submitter="manager1", current_node="复核")
    h = await login_as("manager1")
    resp = await _put(client, h, order.id, "resubmit", note="补充后重新提交")
    assert resp.status_code == 200, resp.text
    order = await db_session.get(BizWorkOrder, order.id)
    assert order.status == "待处理"
    assert order.current_node == "初审"
    assert order.handler_id is None  # 回到待处理，需重新分配
    assert order.flow_log[-1]["action"] == "resubmit"


# ---------------------------------------------------------------------------
# 非法迁移（至少 5 个）：400，状态与 flow_log 不变
# ---------------------------------------------------------------------------
ILLEGAL_CASES = [
    # (初始状态, action, 操作者) —— 操作者都是合法人选，只测状态机
    ("待处理", "approve", "admin"),
    ("待处理", "submit", "advisor1"),
    ("已完成", "approve", "admin"),
    ("已完成", "submit", "advisor1"),
    ("已驳回", "approve", "admin"),
    ("处理中", "approve", "admin"),
]


@pytest.mark.parametrize("status,action,operator", ILLEGAL_CASES)
async def test_illegal_transition_400(client, world, login_as, make_order, db_session, status, action, operator):
    order = await make_order(status=status, handler="advisor1")
    h = await login_as(operator)
    before_status, before_flow = await _flow_of(db_session, order.id)
    resp = await _put(client, h, order.id, action, handler_id=world.users["advisor1"].id)
    assert resp.status_code == 400, resp.text
    after_status, after_flow = await _flow_of(db_session, order.id)
    assert after_status == before_status == status
    assert len(after_flow) == len(before_flow)


async def test_unknown_action_400(client, world, login_as, make_order):
    order = await make_order(status="待处理")
    h = await login_as("admin")
    resp = await _put(client, h, order.id, "cancel")
    assert resp.status_code == 400, resp.text


# ---------------------------------------------------------------------------
# 操作人
# ---------------------------------------------------------------------------
async def test_approve_by_non_admin_forbidden(client, world, login_as, make_order):
    order = await make_order(status="待审核", handler="advisor1")
    h = await login_as("advisor1")
    resp = await _put(client, h, order.id, "approve")
    assert resp.status_code == 403, resp.text


async def test_assign_by_non_admin_forbidden(client, world, login_as, make_order):
    order = await make_order(status="待处理")
    h = await login_as("manager1")
    resp = await _put(client, h, order.id, "assign", handler_id=world.users["advisor1"].id)
    assert resp.status_code == 403, resp.text


async def test_submit_by_non_handler_forbidden(client, world, login_as, make_order):
    order = await make_order(status="处理中", handler="advisor1")
    h = await login_as("advisor2")  # 不是当前处理人
    resp = await _put(client, h, order.id, "submit")
    assert resp.status_code == 403, resp.text


async def test_resubmit_by_non_submitter_forbidden(client, world, login_as, make_order):
    order = await make_order(status="已驳回", submitter="manager1", handler="advisor1")
    h = await login_as("manager2")  # 不是提交人
    resp = await _put(client, h, order.id, "resubmit")
    assert resp.status_code == 403, resp.text


async def test_assign_requires_handler_id(client, world, login_as, make_order):
    order = await make_order(status="待处理")
    h = await login_as("admin")
    resp = await _put(client, h, order.id, "assign")
    assert resp.status_code == 400, resp.text


# ---------------------------------------------------------------------------
# 业务留痕工单调用流转一律 400
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("order_type", ["产品申购", "产品赎回", "资金转账", "信息变更"])
async def test_business_trace_order_transition_400(client, world, login_as, make_order, db_session, order_type):
    order = await make_order(order_type=order_type, status="已完成", current_node="完成", transaction_id=1)
    h = await login_as("admin")
    before_status, before_flow = await _flow_of(db_session, order.id)
    resp = await _put(client, h, order.id, "approve")
    assert resp.status_code == 400, resp.text
    # 即使是待处理状态的业务留痕工单也不能人工流转
    order2 = await make_order(order_type=order_type, status="待处理", transaction_id=2)
    resp = await _put(client, h, order2.id, "assign", handler_id=world.users["advisor1"].id)
    assert resp.status_code == 400, resp.text
    after_status, after_flow = await _flow_of(db_session, order.id)
    assert after_status == before_status and len(after_flow) == len(before_flow)


# ---------------------------------------------------------------------------
# 列表范围
# ---------------------------------------------------------------------------
async def test_list_scope(client, world, login_as, make_order):
    # cust3 属于 advisor2/manager2；工单分布：
    # o1 cust1 投诉建议（无处理人）—— advisor1/manager1 名下可见
    # o2 cust2 投诉建议，处理人 advisor1 —— advisor1 因"指派给自己"可见（即使不是名下客户）
    # o3 cust2 风评重做 —— advisor1/manager1 不可见，advisor2 名下可见
    # o4 cust1 可疑交易上报 —— 风控专员可见
    o1 = await make_order(customer="cust1", order_type="投诉建议")
    o2 = await make_order(customer="cust2", order_type="投诉建议", handler="advisor1")
    o3 = await make_order(customer="cust2", order_type="风评重做", submitter="advisor2")
    o4 = await make_order(customer="cust1", order_type="可疑交易上报", alert_id=99)

    async def visible_ids(key: str, **params) -> set[int]:
        h = await login_as(key)
        ids = set()
        page = 1
        while True:
            resp = await client.get("/api/workorder/list", params={**params, "page": page, "page_size": 100}, headers=h)
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            ids.update(item["id"] for item in data["items"])
            if page * 100 >= data["total"] or not data["items"]:
                return ids
            page += 1

    ids_a1 = await visible_ids("advisor1")
    assert o1.id in ids_a1 and o4.id in ids_a1  # 名下客户的工单
    assert o2.id in ids_a1  # 指派给自己的（尽管不是名下客户）
    assert o3.id not in ids_a1  # 既不名下也没指派给他

    ids_a2 = await visible_ids("advisor2")
    assert o2.id in ids_a2 and o3.id in ids_a2  # 名下客户的
    assert o1.id not in ids_a2

    ids_m1 = await visible_ids("manager1")
    assert o1.id in ids_m1 and o3.id not in ids_m1

    ids_risk = await visible_ids("risk")
    assert ids_risk & {o1.id, o2.id, o3.id, o4.id} == {o4.id}  # 风控专员只看可疑交易上报

    ids_admin = await visible_ids("admin")
    assert {o1.id, o2.id, o3.id, o4.id} <= ids_admin  # 管理员看全部

    # 筛选：status 与 order_type
    ids_filter = await visible_ids("admin", order_type="投诉建议")
    assert o1.id in ids_filter and o2.id in ids_filter and o3.id not in ids_filter
    ids_status = await visible_ids("admin", status="待处理")
    assert o1.id in ids_status


# ---------------------------------------------------------------------------
# 客户范围（OQ-54 修订 OQ-51）：客户有 workorder.view，看本人名下（customer_id）
# 的全部工单——员工代录的工单客户同样可见（原始需求"按 customer_id 查询客户
# 所有工单历史"）；并可对已驳回的本人名下工单重新提交。
# ---------------------------------------------------------------------------
async def test_list_customer_scoped_by_customer_id(client, world, login_as, make_order):
    # o1：cust1 名下、cust1 本人提交；o2：cust1 名下、客户经理代录（生产主路径）；
    # o3：cust2 名下。cust1 登录能看到 o1 和 o2，看不到 o3（他户工单）
    o1 = await make_order(customer="cust1", order_type="投诉建议", submitter="cust1", status="已驳回")
    o2 = await make_order(customer="cust1", order_type="投诉建议", submitter="manager1")
    o3 = await make_order(customer="cust2", order_type="投诉建议", submitter="cust2")
    h = await login_as("cust1")
    resp = await client.get("/api/workorder/list", params={"page": 1, "page_size": 100}, headers=h)
    assert resp.status_code == 200, resp.text
    ids = {item["id"] for item in resp.json()["data"]["items"]}
    assert o1.id in ids
    assert o2.id in ids  # 员工代录的工单客户可见（OQ-54 的核心口径变化）
    assert o3.id not in ids
    # 客户视角下掩码口径不变
    item = next(i for i in resp.json()["data"]["items"] if i["id"] == o1.id)
    assert item["customer_name"] == "张*"


async def test_list_analyst_still_forbidden(client, world, login_as):
    # 内部员工（经营分析）没有 workorder.view，依旧 403（OQ-38 只能查聚合统计）
    h = await login_as("analyst")
    resp = await client.get("/api/workorder/list", headers=h)
    assert resp.status_code == 403, resp.text


async def test_resubmit_by_customer_owner(client, world, login_as, make_order, db_session):
    order = await make_order(status="已驳回", submitter="cust1", handler="advisor1", current_node="复核")
    h = await login_as("cust1")
    resp = await _put(client, h, order.id, "resubmit", note="补充材料后重新提交")
    assert resp.status_code == 200, resp.text
    order = await db_session.get(BizWorkOrder, order.id)
    assert order.status == "待处理"
    assert order.handler_id is None
    assert order.flow_log[-1]["action"] == "resubmit"


async def test_resubmit_by_customer_on_staff_filed_order(client, world, login_as, make_order, db_session):
    # 生产主路径（OQ-54）：工单是 cust1 名下、客户经理代录（submitter=manager1），
    # 被驳回后客户本人可以重新提交——员工代录的驳回重提闭环
    order = await make_order(status="已驳回", customer="cust1", submitter="manager1", handler="advisor1")
    h = await login_as("cust1")
    resp = await _put(client, h, order.id, "resubmit", note="客户补充材料后重提")
    assert resp.status_code == 200, resp.text
    order = await db_session.get(BizWorkOrder, order.id)
    assert order.status == "待处理"
    assert order.handler_id is None
    assert order.flow_log[-1]["action"] == "resubmit"


async def test_resubmit_by_other_customer_forbidden(client, world, login_as, make_order):
    # cust2 对 cust1 名下的工单执行 resubmit：既不是提交人也不是名下客户 → 403
    order = await make_order(status="已驳回", customer="cust1", submitter="manager1", handler="advisor1")
    h = await login_as("cust2")
    resp = await _put(client, h, order.id, "resubmit")
    assert resp.status_code == 403, resp.text


async def test_resubmit_by_customer_not_own_even_if_submitted_by_self_forbidden(client, world, login_as, make_order):
    # cust2 本人提交过、但工单对象是 cust1：submitter 命中 cust2，属于提交人语义，允许；
    # 反向——cust1 不是提交人但名下命中，同样允许。这里验证交叉场景：
    # cust2 对"cust1 提交、cust1 名下"的工单无任何身份命中 → 403
    order = await make_order(status="已驳回", customer="cust1", submitter="cust1", handler="advisor1")
    h = await login_as("cust2")
    resp = await _put(client, h, order.id, "resubmit")
    assert resp.status_code == 403, resp.text


@pytest.mark.parametrize("action", ["approve", "reject", "send_back", "assign"])
async def test_customer_admin_actions_forbidden(client, world, login_as, make_order, action):
    # 客户不是管理员，即使对自己的工单也不能执行审批类动作（人物级判定不依赖权限码）
    order = await make_order(
        status="待审核", customer="cust1", submitter="cust1", handler="advisor1", current_node="复核"
    )
    h = await login_as("cust1")
    resp = await _put(client, h, order.id, action, handler_id=world.users["advisor1"].id, note="x")
    assert resp.status_code == 403, resp.text


async def test_customer_handler_actions_forbidden(client, world, login_as, make_order):
    # submit/request_info 要求是当前处理人；客户是 CUSTOMER 不可能是处理人 → 403
    order = await make_order(status="处理中", customer="cust1", submitter="cust1", handler="advisor1")
    h = await login_as("cust1")
    for action in ("submit", "request_info"):
        resp = await _put(client, h, order.id, action, note="x")
        assert resp.status_code == 403, resp.text


async def test_list_customer_info_masked(client, world, login_as, make_order):
    await make_order(customer="cust1", order_type="投诉建议")
    h = await login_as("advisor1")
    resp = await client.get("/api/workorder/list", headers=h)
    item = next(i for i in resp.json()["data"]["items"] if i["customer_id"] == world.users["cust1"].id)
    assert item["customer_name"] == "张*"
    assert item["customer_phone"] == "138****5678"


async def test_list_pagination(client, world, login_as, make_order):
    for _ in range(3):
        await make_order(customer="cust1", order_type="投诉建议")
    h = await login_as("admin")
    resp = await client.get("/api/workorder/list", params={"page": 1, "page_size": 2}, headers=h)
    data = resp.json()["data"]
    assert len(data["items"]) == 2 and data["total"] >= 3 and data["page"] == 1


# ---------------------------------------------------------------------------
# 事件发布
# ---------------------------------------------------------------------------
async def test_event_published_after_transition(client, world, login_as, make_order):
    order = await make_order(status="待处理", customer="cust1")
    h = await login_as("admin")

    pubsub = get_redis().pubsub()
    await pubsub.subscribe(CHANNEL)
    try:
        resp = await _put(client, h, order.id, "assign", handler_id=world.users["advisor1"].id)
        assert resp.status_code == 200, resp.text
        msg = await asyncio.wait_for(_next_message(pubsub), 3.0)
    finally:
        await pubsub.unsubscribe(CHANNEL)
        await pubsub.aclose()

    assert msg["event_type"] == "work_order_change"
    assert msg["source_agent"] == "system"
    payload = msg["payload"]
    assert payload["order_id"] == order.id
    assert payload["work_order_no"] == order.work_order_no
    assert payload["order_type"] == "投诉建议"
    assert payload["customer_id"] == world.users["cust1"].id
    assert payload["old_status"] == "待处理"
    assert payload["new_status"] == "处理中"
    assert payload["handler_id"] == world.users["advisor1"].id
    assert payload["flow_seq"] == 2  # create 是第 1 条，assign 是第 2 条


async def test_event_published_on_create(client, world, login_as):
    h = await login_as("manager1")
    pubsub = get_redis().pubsub()
    await pubsub.subscribe(CHANNEL)
    try:
        resp = await client.post(
            "/api/workorder",
            json={"order_type": "投诉建议", "customer_id": world.users["cust1"].id},
            headers=h,
        )
        assert resp.status_code == 200, resp.text
        msg = await asyncio.wait_for(_next_message(pubsub), 3.0)
    finally:
        await pubsub.unsubscribe(CHANNEL)
        await pubsub.aclose()
    payload = msg["payload"]
    assert payload["old_status"] is None
    assert payload["new_status"] == "待处理"
    assert payload["flow_seq"] == 1


async def test_no_event_on_failed_transition(client, world, login_as, make_order):
    # 非法迁移走 400、事务回滚，不能发布 work_order_change
    order = await make_order(status="待处理")
    h = await login_as("admin")

    pubsub = get_redis().pubsub()
    await pubsub.subscribe(CHANNEL)

    async def collect(q: asyncio.Queue):
        async for msg in pubsub.listen():
            if msg["type"] == "message":
                await q.put(json.loads(msg["data"]))

    q: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(collect(q))
    try:
        resp = await _put(client, h, order.id, "approve")  # 待处理 → approve 非法
        assert resp.status_code == 400, resp.text
        await asyncio.sleep(0.5)
        assert q.empty(), "失败的迁移不应发布事件"
    finally:
        task.cancel()
        await pubsub.unsubscribe(CHANNEL)
        await pubsub.aclose()
