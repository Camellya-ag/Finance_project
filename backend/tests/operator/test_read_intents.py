"""三个新增只读意图必须走客户范围授权。"""

import pytest

from tests.operator.conftest import CUST, new_sid

pytestmark = pytest.mark.db


@pytest.mark.parametrize(("keyword", "tool", "key"), [
    ("查持仓", "query_holdings", "holdings"),
    ("查交易", "query_transactions", "transactions"),
    ("查资料", "query_customer", "customer_id"),
])
async def test_read_intent_respects_customer_scope(ow, chat, llm, keyword, tool, key):
    llm.on(keyword, tool, customer_name=CUST)
    allowed = (await chat("advisor1", f"{keyword}张三", sid=new_sid())).to_data()
    assert allowed["status"] == "accepted" and key in allowed["result"]
    denied = (await chat("advisor2", f"{keyword}张三", sid=new_sid())).to_data()
    assert denied["status"] == "rejected" and denied["code"] == 403
