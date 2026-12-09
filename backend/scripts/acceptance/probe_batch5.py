"""验收复现第八批：R5 越级申购、空回复、工单流转。"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx  # noqa: E402

BASE = "http://127.0.0.1:8010"
ATONG_ID = 290425


def login(client: httpx.Client, username: str) -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": "Test@1234"})
    return resp.json()["data"]["access_token"]


def chat(client: httpx.Client, token: str, agent: str, message: str, customer_id: int | None = None) -> dict:
    body: dict = {"agent_type": agent, "session_id": uuid.uuid4().hex, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    return resp.json()


def api(client: httpx.Client, token: str, method: str, path: str, **kw) -> tuple[int, dict]:
    resp = client.request(method, path, headers={"Authorization": f"Bearer {token}"}, timeout=60, **kw)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {}


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        advisor = login(client, "advisor_li")
        analyst = login(client, "analyst_zhao")
        risk = login(client, "risk_qian")
        admin = login(client, "admin")

        print("【T1 王建国(C4) 申购 R5 产品（应被适当性拒绝）】")
        d = chat(client, advisor, "operator", "帮王建国申购XX半导体先锋股票 5万")
        dd = d.get("data") or {}
        print(f"  code={d.get('code')} status={dd.get('status')} reply={(dd.get('reply') or '')[:120]}")

        print()
        print("【T2 分析 Agent 空回复复测】")
        for q in ("今天申购了几笔", "今天申购总额", "今天新增了几个客户"):
            d = chat(client, analyst, "analyst", q)
            dd = d.get("data") or {}
            ans = (dd.get("answer") or dd.get("reply") or "")
            print(f"  [{q}] code={d.get('code')} len={len(ans)} answer={ans[:100]!r}")
            if dd.get("degraded"):
                print(f"    degraded: {dd['degraded']}")

        print()
        print("【T3 工单流转：可疑交易上报工单的生命周期】")
        _, d = api(client, risk, "GET", "/api/workorder/list", params={"page_size": 5, "order_type": "可疑交易上报"})
        items = (d.get("data") or {}).get("items") or []
        print(f"  可疑上报工单 {len(items)} 条")
        wo = None
        for it in items[:3]:
            print(f"  id={it.get('id')} {it.get('order_no')} {it.get('status')} 处理人={it.get('handler_id')}")
            if it.get("status") == "待处理":
                wo = it
        if wo:
            wid = wo["id"]
            print(f"  -- 用未处理工单 id={wid} 试流转 --")
            code, d = api(client, admin, "PUT", f"/api/workorder/{wid}", json={"action": "assign", "handler_id": 1185})
            print(f"  admin assign: HTTP {code} code={d.get('code')} msg={(d.get('message') or '')[:80]}")
            code, d = api(client, risk, "PUT", f"/api/workorder/{wid}", json={"action": "submit", "note": "核查完成，交易为客户本人正常转账"})
            print(f"  risk submit: HTTP {code} code={d.get('code')} msg={(d.get('message') or '')[:80]}")
            code, d = api(client, admin, "PUT", f"/api/workorder/{wid}", json={"action": "approve", "note": "验收审核"})
            print(f"  admin approve: HTTP {code} code={d.get('code')} msg={(d.get('message') or '')[:80]}")
        else:
            print("  （没有待处理工单可测流转）")


if __name__ == "__main__":
    main()
