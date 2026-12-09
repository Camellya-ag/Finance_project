"""验收复现第十批：预警处置链、知识库管理、图谱、客服话术细节。"""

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


def api(client: httpx.Client, token: str, method: str, path: str, **kw) -> tuple[int, dict]:
    resp = client.request(method, path, headers={"Authorization": f"Bearer {token}"}, timeout=60, **kw)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {"raw": resp.text[:150]}


def chat(client: httpx.Client, token: str, agent: str, message: str, customer_id: int | None = None) -> dict:
    body: dict = {"agent_type": agent, "session_id": uuid.uuid4().hex, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    return resp.json()


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        risk = login(client, "risk_qian")
        admin = login(client, "admin")
        customer = login(client, "atong")

        print("【V1 预警处置链】")
        _, d = api(client, risk, "GET", "/api/risk/alerts", params={"customer_id": ATONG_ID, "page_size": 5})
        items = (d.get("data") or {}).get("items") or []
        print(f"  预警 {len(items)} 条")
        target = None
        for it in items[:5]:
            print(f"  {it.get('alert_no')} level={it.get('alert_level')} status={it.get('status')}")
            if it.get("status") == "未处理":
                target = it.get("alert_id") or it.get("id")
        if target:
            code, d = api(client, risk, "PUT", f"/api/risk/alert/{target}/handle", json={"action": "confirm", "handle_result": "核查：客户本人正常转账"})
            print(f"  处置(confirm): HTTP {code} code={d.get('code')} msg={(d.get('message') or '')[:80]}")
            code, d = api(client, risk, "GET", f"/api/risk/alert/{target}")
            dd = d.get("data") or {}
            print(f"  处置后详情: status={dd.get('status')} trigger_rules={str(dd.get('trigger_rules'))[:80]} handle_result={(dd.get('handle_result') or '')[:40]!r}")
            code, d = api(client, risk, "PUT", f"/api/risk/alert/{target}/handle", json={"action": "dismiss", "handle_result": "再改"})
            print(f"  重复处置(应为4xx): HTTP {code} msg={(d.get('message') or '')[:60]}")

        print()
        print("【V2 知识库管理（管理员）】")
        code, d = api(client, admin, "GET", "/api/knowledge/list", params={"page_size": 5})
        items = (d.get("data") or {}).get("items") or []
        print(f"  知识库文档 {len(items)} 条（前5）")
        for it in items[:3]:
            print(f"  {it.get('doc_key')} 状态={it.get('status')} 版本={it.get('version')}")
        code, d = api(client, risk, "GET", "/api/knowledge/list", params={"page_size": 5})
        print(f"  风控访问知识库管理: HTTP {code}（应 403）")

        print()
        print("【V3 图谱接口】")
        code, d = api(client, admin, "GET", "/api/graph/stats")
        print(f"  stats: HTTP {code} data={str(d.get('data'))[:150]}")
        code, d = api(client, risk, "GET", "/api/graph/visualization", params={"customer_id": ATONG_ID})
        dd = d.get("data") or {}
        nodes = dd.get("nodes") or []
        edges = dd.get("edges") or dd.get("links") or []
        print(f"  visualization: HTTP {code} 节点={len(nodes)} 边={len(edges)}")

        print()
        print("【V4 客服话术细节核查】")
        d = chat(client, customer, "customer", "你们客服电话是多少", customer_id=ATONG_ID)
        print(f"  客服电话问法: {((d.get('data') or {}).get('reply') or '')[:120]}")
        d = chat(client, customer, "customer", "风评有效期过了还能买理财吗", customer_id=ATONG_ID)
        print(f"  风评过期问法2: {((d.get('data') or {}).get('reply') or '')[:120]}")


if __name__ == "__main__":
    main()
