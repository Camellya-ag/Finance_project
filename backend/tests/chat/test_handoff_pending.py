"""人工服务请求先授权再落库，不声称已经接通。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.workflows import customer_graph
from app.core.exceptions import ForbiddenError


async def test_handoff_authorizes_and_persists(monkeypatch):
    db = SimpleNamespace(execute=AsyncMock(), commit=AsyncMock(), scalar=AsyncMock(return_value=SimpleNamespace(
        id=17, requester_id=20, customer_id=30, status="待处理",
    )))
    ctx = SimpleNamespace(principal=SimpleNamespace(is_customer=False, user_id=20),
                          request=SimpleNamespace(customer_id=30, session_id="sid"), turn_no=1, db=db)
    auth = AsyncMock()
    monkeypatch.setattr(customer_graph, "authorize", auth)
    result = await customer_graph.handoff({}, SimpleNamespace(context=SimpleNamespace(ctx=ctx)))
    assert auth.await_args.args[1] == "chat.customer"
    assert auth.await_args.args[2].customer_id == 30
    assert db.execute.await_count == 1 and db.commit.await_count == 1
    assert result["result"].extras["handoff"] == {"id": 17, "status": "待处理"}
    assert "尚未接通" in result["result"].text


async def test_handoff_denied_before_write(monkeypatch):
    db = SimpleNamespace(execute=AsyncMock())
    ctx = SimpleNamespace(principal=SimpleNamespace(is_customer=False, user_id=20),
                          request=SimpleNamespace(customer_id=30, session_id="sid"), turn_no=1, db=db)
    monkeypatch.setattr(customer_graph, "authorize", AsyncMock(side_effect=ForbiddenError("不允许执行该操作")))
    with pytest.raises(ForbiddenError):
        await customer_graph.handoff({}, SimpleNamespace(context=SimpleNamespace(ctx=ctx)))
    db.execute.assert_not_awaited()
