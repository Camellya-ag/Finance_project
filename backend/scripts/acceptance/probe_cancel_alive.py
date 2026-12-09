"""验证 Q-09 关键疑点：「算了不转了」之后，待确认令牌是否仍然存活。

验证方法：发起转账 → 说「算了不转了」→ 再发"确认"（不带 token，走会话最新令牌）。
若被执行则证明取消失败是真实资金风险。若执行了，流水本身是测试账号的演示数据，登记待清理。
"""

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


def say(client: httpx.Client, token: str, session: str, message: str, customer_id: int | None = None) -> dict:
    body: dict = {"agent_type": "operator", "session_id": session, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    data = resp.json()
    d = data.get("data") or {}
    reply = (d.get("reply") or "")[:150].replace("\n", " ")
    print(f"  [{message[:22]}] -> {d.get('status')} {reply}")
    if d.get("result"):
        print(f"    result: {str(d['result'])[:160]}")
    return d


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        manager = login(client, "manager_sun")
        s = uuid.uuid4().hex
        print("【P1 验证：取消失败后令牌是否仍活】")
        say(client, manager, s, "阿通要转笔钱出去", ATONG_ID)
        say(client, manager, s, "转8万", ATONG_ID)
        say(client, manager, s, "收款的是李四", ATONG_ID)
        d = say(client, manager, s, "账号6222020200112233", ATONG_ID)
        # LLM 抽取不稳定：可能还追问户名/账号，最多补答两轮
        for _ in range(2):
            if d.get("pending_confirm"):
                break
            reply = d.get("reply") or ""
            if "户名" in reply:
                d = say(client, manager, s, "户名李四", ATONG_ID)
            elif "账号" in reply:
                d = say(client, manager, s, "账号6222020200112233", ATONG_ID)
            else:
                break
        if not d.get("pending_confirm"):
            print("  !! 未走到确认卡，无法验证")
            return
        say(client, manager, s, "算了不转了", ATONG_ID)
        print("  -- 现在发『确认』试探令牌是否还活着 --")
        d2 = say(client, manager, s, "确认", ATONG_ID)
        if d2.get("status") == "accepted":
            print("  !! 确认被执行：取消失败属实，令牌在用户以为取消后仍可执行")
        else:
            print("  ok：确认未执行，取消已生效")


if __name__ == "__main__":
    main()
