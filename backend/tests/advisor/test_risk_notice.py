"""投顾推荐直接读取未结案红色预警。"""

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from app.model.entities import FinRiskAlert
from tests.advisor.test_advisor_graph import SpyGraph, _ctx, _run_subgraph

pytestmark = pytest.mark.db


async def test_red_notice_disappears_after_resolution(db_session, seed, llm):
    alert = FinRiskAlert(
        alert_no=f"T{uuid4().hex[:20]}", customer_id=seed.customer_b, alert_source="规则命中",
        alert_type="疑似洗钱", alert_level="高", confidence=Decimal("0.85"), trigger_rules=["RW-001"],
        history_hits=[], transaction_ids=[],
    )
    db_session.add(alert)
    await db_session.flush()
    ctx = _ctx(db_session, seed.users["advisor_li"], customer_id=seed.customer_b, intent="产品推荐", graph=SpyGraph())
    _, result = await _run_subgraph(ctx)
    assert alert.alert_no in result.extras["risk_alert_notice"]
    assert result.extras["risk_alert_notice"] in result.text
    alert.status = "已排除"
    alert.handler_id = seed.users["advisor_li"].id
    alert.handle_result = "测试排除"
    alert.handle_time = datetime.now()
    await db_session.flush()
    _, after = await _run_subgraph(ctx)
    assert alert.alert_no not in (after.extras["risk_alert_notice"] or "")
