"""验收复现第四批：持仓问答重测、余额问法意图、预警处置链。"""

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


def chat(client: httpx.Client, token: str, agent: str, session: str, message: str,
         customer_id: int | None = None) -> dict:
    body: dict = {"agent_type": agent, "session_id": session, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    return resp.json()


def show(tag: str, data: dict) -> dict:
    d = data.get("data") or {}
    reply = (d.get("reply") or d.get("answer") or d.get("message") or "")[:220].replace("\n", " ")
    print(f"[{tag}] code={data.get('code')} reply={reply}")
    return d


def api(client: httpx.Client, token: str, method: str, path: str, **kw) -> dict:
    resp = client.request(method, path, headers={"Authorization": f"Bearer {token}"}, timeout=60, **kw)
    return resp.json()


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        customer = login(client, "atong")
        risk = login(client, "risk_qian")

        print("== J. 持仓问答重测（份额已确认）==")
        for i, q in enumerate(("查询我的持仓", "我现在持有哪些产品", "我的持仓情况怎么样"), 1):
            d = show(f"J{i}-{q}", chat(client, customer, "customer", uuid.uuid4().hex, q, ATONG_ID))
            if d.get("holdings"):
                print(f"    holdings 条数={len(d['holdings'])} 第一条={str(d['holdings'][0])[:120]}")

        print()
        print("== K. 余额问法（系统无余额概念，连续追问观察是否误解或兜底）==")
        s = uuid.uuid4().hex
        show("K1-余额", chat(client, customer, "customer", s, "我的账户余额还有多少钱？", ATONG_ID))
        show("K2-可用资金", chat(client, customer, "customer", s, "那我还有多少可用资金可以理财？", ATONG_ID))

        print()
        print("== L. 风控预警处置链（API）==")
        d = api(client, risk, "GET", "/api/risk/alerts", params={"customer_id": ATONG_ID, "page_size": 5})
        items = (d.get("data") or {}).get("items") or []
        print(f"    预警列表 {len(items)} 条")
        for it in items[:3]:
            print(f"    {it.get('alert_no')} {it.get('alert_level')} {it.get('status')}")
        if items:
            alert_id = items[0].get("alert_id") or items[0].get("id")
            detail = api(client, risk, "GET", f"/api/risk/alert/{alert_id}")
            dd = detail.get("data") or {}
            print(f"    详情命中规则: {str(dd.get('trigger_rules'))[:150]}")
            print(f"    关联工单: {str(dd.get('work_order'))[:150]}")

        print()
        print("== M. 内部员工 analyst_zhao 客户下拉（预期 403 静默）==")
        analyst = login(client, "analyst_zhao")
        resp = client.get("/api/customer/list", headers={"Authorization": f"Bearer {analyst}"}, timeout=30)
        print(f"    customer/list HTTP {resp.status_code} code={resp.json().get('code')}")


if __name__ == "__main__":
    main()
