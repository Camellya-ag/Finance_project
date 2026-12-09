"""验收复现第十三批：SSE final 结构、超额赎回确认后是否执行、可疑意图变体。"""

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


def say(client: httpx.Client, token: str, session: str, message: str,
        customer_id: int | None = None, confirm_token: str | None = None) -> dict:
    body: dict = {"agent_type": "operator", "session_id": session, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    if confirm_token:
        body["confirm_token"] = confirm_token
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    data = resp.json()
    d = data.get("data") or {}
    reply = (d.get("reply") or "")[:170].replace("\n", " ")
    print(f"  [{message[:24]}] -> {d.get('status')} {reply}")
    return d


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        advisor = login(client, "advisor_li")
        customer = login(client, "atong")

        print("【Y1 SSE final 事件结构】")
        body = {"agent_type": "customer", "session_id": uuid.uuid4().hex, "message": "查询我的持仓", "customer_id": ATONG_ID}
        lines = []
        with client.stream("POST", "/api/chat/stream", json=body,
                           headers={"Authorization": f"Bearer {customer}"}, timeout=120) as resp:
            for line in resp.iter_lines():
                if line.startswith("data:"):
                    lines.append(line)
        print(f"  总 data 行数: {len(lines)}")
        if lines:
            print(f"  首行: {lines[0][:130]}")
            print(f"  末行: {lines[-1][:200]}")
            has_done = any("[DONE]" in x for x in lines)
            print(f"  [DONE] 收尾: {has_done}")

        print()
        print("【Y2 超额赎回确认后是否执行（14713 持仓赎 20000）】")
        s = uuid.uuid4().hex
        d = say(client, advisor, s, "帮阿通赎回XX稳健增利债券A 20000份", ATONG_ID)
        pc = d.get("pending_confirm") or {}
        if pc:
            say(client, advisor, s, "确认", ATONG_ID, confirm_token=pc["confirm_token"])
        else:
            print("  （未出现确认卡，无法验证）")

        print()
        print("【Y3 可疑意图：更自然的变体问法（都不含精确关键词）】")
        s = uuid.uuid4().hex
        for i, q in enumerate([
            "转账一次最多转多少",
            "转账额度有没有限制",
            "拆成几笔转出去行不行",
        ], 1):
            body = {"agent_type": "customer", "session_id": s, "message": q, "customer_id": ATONG_ID}
            resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {customer}"}, timeout=120)
            d2 = resp.json().get("data") or {}
            print(f"  第{i}次 [{q[:16]}] reply={(d2.get('reply') or '')[:90]}")

        print()
        print("【Y4 可疑意图：严格按关键词的问法（基线对照）】")
        s = uuid.uuid4().hex
        for i, q in enumerate([
            "转账限额是多少",
            "转账限额会不会变",
            "转账限额能提高吗",
        ], 1):
            body = {"agent_type": "customer", "session_id": s, "message": q, "customer_id": ATONG_ID}
            resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {customer}"}, timeout=120)
            d2 = resp.json().get("data") or {}
            print(f"  第{i}次 [{q[:16]}] reply={(d2.get('reply') or '')[:90]}")


if __name__ == "__main__":
    main()
