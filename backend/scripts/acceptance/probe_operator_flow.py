"""复现验收问题：业务操作 Agent 申购多轮对话（缺金额追问 → 回答金额 → 是否继续）。

用 JSON 对话入口 `/api/chat`（非流式），同一 session_id 保持上下文。
只读验证为主：走到二次确认卡片出现即停，不点确认、不产生真实流水。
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


def chat(client: httpx.Client, token: str, session: str, message: str, customer_id: int | None = None) -> dict:
    body = {"agent_type": "operator", "session_id": session, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=120)
    return resp.json()


def show(tag: str, data: dict) -> None:
    d = data.get("data") or {}
    status = d.get("status")
    reply = (d.get("reply") or d.get("message") or "")[:160].replace("\n", " ")
    print(f"[{tag}] http_code={data.get('code')} status={status} reply={reply}")
    if d.get("pending_confirm"):
        print(f"    pending_confirm: {str(d['pending_confirm'])[:200]}")
    if d.get("candidates"):
        print(f"    candidates: {str(d['candidates'])[:200]}")


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=120) as client:
        token = login(client, "advisor_li")
        session = uuid.uuid4().hex

        print("== 场景 1：申购缺金额 → 追问 → 回复「2w」==")
        r1 = chat(client, token, session, "帮当前咨询客户申购XX稳健增利债券A", ATONG_ID)
        show("1-发起", r1)
        r2 = chat(client, token, session, "2w", ATONG_ID)
        show("2-回复2w", r2)
        r3 = chat(client, token, session, "20000元", ATONG_ID)
        show("3-回复20000元", r3)
        r4 = chat(client, token, session, "2万元", ATONG_ID)
        show("4-回复2万元", r4)

        print()
        print("== 场景 2：新会话，一句话带完整金额 ==")
        session2 = uuid.uuid4().hex
        r5 = chat(client, token, session2, "帮客户阿通申购XX稳健增利债券A 20万元", None)
        show("5-完整指令", r5)
        if (r5.get("data") or {}).get("status") == "pending_confirm":
            print("    （走到二次确认即停止，不确认，避免产生流水）")

        print()
        print("== 场景 3：R5 产品适当性拦截 ==")
        session3 = uuid.uuid4().hex
        r6 = chat(client, token, session3, "帮客户阿通申购XX半导体先锋股票5万元", None)
        show("6-R5申购", r6)


if __name__ == "__main__":
    main()
