"""内部员工（经营分析，OQ-38）：权限码、对象级一律拒绝、数据分析只返回汇总、种子与权限配置。

用户在回滚事务里造（tests/conftest.py 的 world.users["analyst"]）；LLM 打桩（FakeAnalystTransport）。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import pytest

from app.core.exceptions import ForbiddenError
from app.core.security.policy import CustomerResource, authorize, load_permission_codes
from app.core.security.principal import principal_from_user
from app.model.enums import EMPLOYEE_ROLE_TO_CODE, RoleCode
from scripts.seed_data import EMPLOYEES, load_permission_config
from tests.conftest import login
from tests.nl2sql.conftest import body, new_sid

pytestmark = pytest.mark.db

ANALYST_CODES = {"chat.customer", "chat.analyst", "graph.stats", "notification.view"}


@pytest.fixture
async def analyst_h(client, world, redis_clean):
    return {"Authorization": f"Bearer {await login(client, 't_analyst')}"}


# ---------------------------------------------------------------------------
# 权限码与对象级
# ---------------------------------------------------------------------------
def test_role_mapping():
    assert EMPLOYEE_ROLE_TO_CODE["内部员工"] == RoleCode.ANALYST


def test_permission_config_grants_analyst_exactly_four_codes():
    roles, perms = load_permission_config()
    assert {"code": "analyst", "name": "内部员工"}.items() <= next(r for r in roles if r["code"] == "analyst").items()
    assert {p["code"] for p in perms if "analyst" in p["grant"]} == ANALYST_CODES


async def test_analyst_permission_codes_in_db(db_session, world):
    assert await load_permission_codes(db_session, world.users["analyst"].id) == ANALYST_CODES


async def test_analyst_is_denied_every_customer_object(db_session, redis_clean, world):
    p = principal_from_user(world.users["analyst"])
    assert p.role == RoleCode.ANALYST
    await authorize(p, "chat.analyst", db=db_session)  # 角色级通过
    for cust in ("cust1", "cust2"):
        with pytest.raises(ForbiddenError):
            await authorize(p, "chat.analyst", CustomerResource(world.users[cust].id), db=db_session)


def test_demo_account_in_seed():
    e = next(e for e in EMPLOYEES if e["username"] == "analyst_zhao")
    assert e["real_name"] == "赵思远" and e["employee_role"] == "内部员工"


# ---------------------------------------------------------------------------
# 接口：能进数据分析和产品列表；画像、风评、适当性、推荐、图谱可视化、下单、工单、知识库管理都 403
# ---------------------------------------------------------------------------
FORBIDDEN = {
    "画像": ("GET", "/api/profile/{c}", None),
    "风评历史": ("GET", "/api/profile/{c}/assessment/history", None),
    "提交风评": ("POST", "/api/risk/assessment", {"customer_id": "{c}", "answers": {}}),
    "适当性检查": ("POST", "/api/risk/suitability-check", {"customer_id": "{c}", "product_id": 1}),
    "投顾与推荐": ("POST", "/api/chat/advisor", {"session_id": "nl2sql-adv", "message": "推荐产品"}),
    "业务操作对话": ("POST", "/api/chat/operator", {"session_id": "nl2sql-op", "message": "申购"}),
    "图谱可视化": ("GET", "/api/graph/visualization/{c}", None),
    "申购": ("POST", "/api/operation/purchase", {"customer_id": "{c}", "product_id": 1, "amount": "1000.00"}),
    "交易进度": ("GET", "/api/operation/transaction/1", None),
    "工单列表": ("GET", "/api/workorder/list", None),
    "知识库管理": ("GET", "/api/knowledge/list", None),
    "用户管理": ("GET", "/api/admin/users", None),
}


def _fill(value, cid: int):
    if isinstance(value, str):
        return int(value.format(c=cid)) if value == "{c}" else value.format(c=cid)
    if isinstance(value, dict):
        return {k: _fill(v, cid) for k, v in value.items()}
    return value


@pytest.mark.parametrize("case", list(FORBIDDEN))
async def test_analyst_forbidden_endpoints(client, world, analyst_h, fake_llm, case):
    method, path, payload = FORBIDDEN[case]
    cid = world.users["cust1"].id
    resp = await client.request(method, path.format(c=cid), json=_fill(payload, cid), headers=analyst_h)
    assert resp.status_code == 403, resp.text


async def test_analyst_can_list_products(client, analyst_h):
    resp = await client.get("/api/product/list", headers=analyst_h)
    assert resp.status_code == 200, resp.text


async def test_analyst_cannot_name_a_customer_in_analyst_chat(client, world, analyst_h, fake_llm):
    resp = await client.post("/api/chat/analyst", json=body(new_sid(), customer_id=world.users["cust1"].id), headers=analyst_h)
    assert resp.status_code == 403
    assert fake_llm.classify_calls == []


# ---------------------------------------------------------------------------
# 端到端：汇总返回；明细被拒且不执行
# ---------------------------------------------------------------------------
async def test_analyst_gets_aggregate_result(client, analyst_h, fake_llm):
    fake_llm.intents["风险等级"] = ("客户统计", 0.95)
    fake_llm.sqls["风险等级"] = "SELECT risk_level_code, COUNT(*) AS cnt FROM v_customer GROUP BY risk_level_code ORDER BY risk_level_code"
    resp = await client.post("/api/chat/analyst", json=body(new_sid(), "统计各风险等级的客户数"), headers=analyst_h)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["sql"].endswith(
        "GROUP BY risk_level_code HAVING COUNT(DISTINCT v_customer.customer_id) >= 3 ORDER BY risk_level_code LIMIT 101"
    )
    assert data["query_result"]["columns"] == ["risk_level_code", "cnt"]
    assert all(row[1] >= 3 for row in data["query_result"]["rows"])
    assert [t["tool"] for t in data["tool_calls"]] == ["nl2sql", "sql_guard", "sql_executor"]
    # 提示词里有内部员工的附加要求，few-shot 只剩汇总类
    system = fake_llm.generate_calls[-1][0]["content"]
    assert "当前用户是内部员工" in system
    assert "customer_name, risk_level, assessment_valid_until" not in system
    assert "CREATE VIEW v_employee" not in system


async def test_analyst_detail_question_is_rejected_without_execution(client, analyst_h, fake_llm):
    fake_llm.intents["姓名"] = ("客户统计", 0.95)
    fake_llm.sqls["姓名"] = "SELECT customer_name, phone FROM v_customer"
    resp = await client.post("/api/chat/analyst", json=body(new_sid(), "列出所有客户的姓名和手机号"), headers=analyst_h)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["reply"] == "内部员工只能查询汇总统计，不能查看单个客户明细"
    assert data["rejected"] is True and data["query_result"] is None
    assert [(t["tool"], t["status"]) for t in data["tool_calls"]] == [("nl2sql", "success"), ("sql_guard", "error")]
    assert fake_llm.interpret_calls == []


async def test_analyst_whitelist_rejection_keeps_generic_text(client, analyst_h, fake_llm):
    fake_llm.sqls["预警"] = "SELECT COUNT(*) FROM v_risk_alert"
    data = (await client.post("/api/chat/analyst", json=body(new_sid(), "预警有多少"), headers=analyst_h)).json()["data"]
    assert data["reply"] == "不允许执行该操作" and data["rejected"] is True


async def test_analyst_work_order_intent_is_403_without_llm_sql(client, analyst_h, fake_llm):
    fake_llm.intents["工单"] = ("工单", 0.95)
    resp = await client.post("/api/chat/analyst", json=body(new_sid(), "各状态的工单有多少"), headers=analyst_h)
    assert resp.status_code == 403
    assert fake_llm.generate_calls == []


async def test_analyst_can_list_top_products(client, analyst_h, fake_llm):
    fake_llm.sqls["收益率"] = "SELECT product_name, expected_return FROM v_product WHERE status = '在售' ORDER BY expected_return DESC LIMIT 5"
    data = (await client.post("/api/chat/analyst", json=body(new_sid(), "收益率最高的 5 只产品"), headers=analyst_h)).json()["data"]
    assert "HAVING" not in data["sql"] and data.get("rejected") is not True
    assert data["query_result"] is not None and data["query_result"]["columns"] == ["product_name", "expected_return"]


async def test_analyst_empty_sql_explains_aggregate_only(client, analyst_h, fake_llm):
    fake_llm.intents["明细"] = ("交易", 0.95)
    fake_llm.sqls["明细"] = ""
    data = (await client.post("/api/chat/analyst", json=body(new_sid(), "看看明细"), headers=analyst_h)).json()["data"]
    assert data["reply"].startswith("内部员工只能查询汇总统计")
    assert data["sql"] is None
