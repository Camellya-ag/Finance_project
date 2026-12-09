"""验收回归：历史收益不能由持仓快照推断。"""

from types import SimpleNamespace

import pytest

from app.ai.agents.base import IntentResult
from app.ai.nl2sql.executor import QueryResult
from app.ai.workflows.analyst_graph import interpret, route_intent


@pytest.mark.parametrize("message", [
    "上季度理财产品总收益率是多少？", "去年投资收益是多少？", "过去一年回报率是多少？",
])
def test_historical_return_requires_history(message):
    state = {"message": message, "intent": IntentResult(name="产品统计", confidence=1)}
    assert route_intent(state) == "historical_return_unavailable"


def test_current_product_expected_return_remains_available():
    state = {"message": "预期收益率最高的产品", "intent": IntentResult(name="产品统计", confidence=1)}
    assert route_intent(state) == "产品统计"


async def test_return_value_is_not_rescaled_by_model():
    state = {
        "query": QueryResult(columns=["total_return"], rows=[["0.617127"]], total_rows=1, truncated=False),
        "prepared": SimpleNamespace(final_sql="SELECT 0.617127 AS total_return"),
        "scope": SimpleNamespace(role="advisor"),
        "intent": IntentResult(name="收益", confidence=1),
    }
    runtime = SimpleNamespace(context=SimpleNamespace(ctx=SimpleNamespace(message="目前收益率是多少")))
    output = await interpret(state, runtime)
    assert "0.617127" in output["result"].text
    assert "61.71%" not in output["result"].text
