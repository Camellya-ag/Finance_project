"""推荐服务与投顾对话使用同一份未结案预警提示。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.model.entities import FinCustomerProfile, FinProduct, FinRiskAlert, SysUser
from app.service.recommendation import recommend
from app.service.suitability import SuitabilityService
from tests.advisor.test_advisor_graph import SpyGraph, _ctx, _run_subgraph
from tests.conftest import _TEST_HASH

pytestmark = pytest.mark.db


@pytest.mark.parametrize(
    ("alerts", "selected"),
    [
        ([], None),
        ([("中", "未处理")], 0),
        ([("高", "处理中")], 0),
        ([("高", "未处理"), ("中", "未处理")], 0),
        ([("高", "已排除")], None),
    ],
)
async def test_notice_agrees_in_recommendation_and_advisor(db_session, llm, monkeypatch, alerts, selected):
    token = uuid4().hex[:12]
    customer = SysUser(
        username=f"test_c_{token}",
        password_hash=_TEST_HASH,
        user_type="CUSTOMER",
        customer_level="普通",
        real_name="测试客户",
    )
    advisor = SysUser(
        username=f"test_a_{token}",
        password_hash=_TEST_HASH,
        user_type="EMPLOYEE",
        employee_role="理财顾问",
        real_name="测试顾问",
    )
    product = FinProduct(product_code=f"T{token}", product_name="测试产品", product_type="债券基金", risk_level="R1")
    db_session.add_all([customer, advisor, product])
    await db_session.flush()
    db_session.add(
        FinCustomerProfile(
            customer_id=customer.id,
            advisor_id=advisor.id,
            risk_level="保守型",
            risk_level_code="C1",
            assessment_valid_until=date.today() + timedelta(days=30),
        )
    )
    rows = []
    for level, status in alerts:
        alert = FinRiskAlert(
            alert_no=f"T{uuid4().hex[:20]}",
            customer_id=customer.id,
            alert_source="规则命中",
            alert_type="疑似洗钱",
            alert_level=level,
            status=status,
            confidence=Decimal("0.85" if level == "高" else "0.65"),
            trigger_rules=["RW-001"],
            history_hits=[],
            transaction_ids=[],
        )
        if status == "已排除":
            alert.handler_id, alert.handle_result, alert.handle_time = advisor.id, "测试排除", datetime.now()
        rows.append(alert)
        db_session.add(alert)
    await db_session.flush()

    async def suitable(_customer_id, _product_ids, _db):
        return [product.id]

    monkeypatch.setattr(SuitabilityService, "filter_suitable", suitable)
    result = await recommend(db_session, customer.id, client=SpyGraph())
    ctx = _ctx(db_session, advisor, customer_id=customer.id, intent="产品推荐", graph=SpyGraph())
    _, chat = await _run_subgraph(ctx)
    if selected is None:
        expected = None
    elif rows[selected].alert_level == "高":
        expected = f"该客户存在未结案的红色风控预警（编号 {rows[selected].alert_no}），推荐仅供参考。"
    else:
        expected = f"该客户存在未结案的风控预警（编号 {rows[selected].alert_no}，等级 中），推荐仅供参考。"
    assert result.to_dict()["risk_alert_notice"] == chat.extras["risk_alert_notice"] == expected
    if expected:
        assert expected in chat.text
