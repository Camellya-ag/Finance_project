"""验收回归：规则台账只能展示实际加载的规则。"""

import pytest


@pytest.mark.parametrize(("role", "status"), [("risk", 200), ("admin", 200), ("advisor1", 403)])
async def test_ledger_permissions_and_contents(client, ready, headers, role, status):
    response = await client.get("/api/risk/rules", headers=await headers(role))
    assert response.status_code == status
    if status == 200:
        data = response.json()["data"]
        assert data["total"] == 20
        assert {r["rule_id"] for r in data["items"]} == {f"RW-{i:03}" for i in range(1, 21)}
        assert all(r["condition"] and r["risk_level"] and r["enabled"] for r in data["items"])
