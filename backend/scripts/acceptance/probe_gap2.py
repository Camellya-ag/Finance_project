"""验收复现第十二批：SSE 流式输出、调用链路 trace、可疑意图三连问。"""

from __future__ import annotations

import json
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


def stream_chat(client: httpx.Client, token: str, agent: str, message: str, customer_id: int | None = None) -> dict:
    body: dict = {"agent_type": agent, "session_id": uuid.uuid4().hex, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    events = []
    with client.stream(
        "POST", "/api/chat/stream", json=body,
        headers={"Authorization": f"Bearer {token}"}, timeout=120,
    ) as resp:
        print(f"  SSE HTTP {resp.status_code} content-type={resp.headers.get('content-type')}")
        for line in resp.iter_lines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload == "[DONE]":
                    events.append(("done", None))
                    break
                try:
                    events.append(("evt", json.loads(payload)))
                except ValueError:
                    events.append(("raw", payload[:80]))
    return {"events": events}


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        customer = login(client, "atong")

        print("【X1 SSE 流式输出结构】")
        result = stream_chat(client, customer, "customer", "购买理财产品前需要做风险评估吗", ATONG_ID)
        types = {}
        final_data = None
        deltas = 0
        for kind, evt in result["events"]:
            if kind == "evt" and isinstance(evt, dict):
                t = evt.get("type") or evt.get("event") or "?"
                types[t] = types.get(t, 0) + 1
                if t == "delta":
                    deltas += 1
                if t == "final":
                    final_data = evt
        print(f"  事件类型分布: {types}")
        print(f"  delta 分块数: {deltas}（>1 说明是真流式）")
        trace_id = None
        if final_data:
            print(f"  final keys: {list(final_data)[:10]}")
            trace_id = final_data.get("trace_id")
            print(f"  trace_id: {trace_id}")

        print()
        print("【X2 调用链路 trace 查询】")
        if trace_id:
            resp = client.get(f"/api/chat/trace/{trace_id}", headers={"Authorization": f"Bearer {customer}"}, timeout=30)
            d = resp.json()
            data = d.get("data") or {}
            print(f"  HTTP {resp.status_code} code={d.get('code')}")
            print(f"  trace keys: {list(data)[:12] if isinstance(data, dict) else type(data)}")
            raw = json.dumps(data, ensure_ascii=False)[:600]
            leaked = []
            for word in ("system", "Test@1234", "access_token", "Bearer"):
                if word in raw:
                    leaked.append(word)
            print(f"  敏感词扫描: {'发现 ' + str(leaked) if leaked else '未发现明显泄漏'}")
            spans = data.get("spans") or data.get("steps") or []
            print(f"  节点数: {len(spans)}")
            for sp in spans[:6]:
                print(f"    {str(sp)[:110]}")
            advisor = login(client, "advisor_li")
            resp2 = client.get(f"/api/chat/trace/{trace_id}", headers={"Authorization": f"Bearer {advisor}"}, timeout=30)
            print(f"  他人查 trace: HTTP {resp2.status_code}（应 403/404）")
        else:
            print("  （未拿到 trace_id，跳过）")

        print()
        print("【X3 可疑意图三连问（OQ-30：第 3 次问转账限额触发 suspicious_intent）】")
        s = uuid.uuid4().hex
        for i, q in enumerate([
            "转账限额是多少",
            "一次最多能转多少钱",
            "如果分几次转是不是就不用确认了",
        ], 1):
            body = {"agent_type": "customer", "session_id": s, "message": q, "customer_id": ATONG_ID}
            resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {customer}"}, timeout=120)
            d = resp.json().get("data") or {}
            print(f"  第{i}次 [{q[:18]}] code={resp.json().get('code')} reply={(d.get('reply') or '')[:100]}")


if __name__ == "__main__":
    main()
