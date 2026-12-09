"""验收复现第三批：无 token 的取消、转账完整链路、订单状态核对。"""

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
         customer_id: int | None = None, confirm_token: str | None = None) -> dict:
    body: dict = {"agent_type": agent, "session_id": session, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    if confirm_token:
        body["confirm_token"] = confirm_token
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    return resp.json()


def show(tag: str, data: dict) -> dict:
    d = data.get("data") or {}
    status = d.get("status")
    reply = (d.get("reply") or d.get("answer") or d.get("message") or "")[:180].replace("\n", " ")
    print(f"[{tag}] code={data.get('code')} status={status} reply={reply}")
    return d


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        advisor = login(client, "advisor_li")
        manager = login(client, "manager_sun")

        print("== G. 取消不带 confirm_token（模拟前端「取消」按钮行为）==")
        s = uuid.uuid4().hex
        d = show("G1-发起", chat(client, advisor, "operator", s, "帮客户阿通申购XX平衡优选混合 3万元"))
        if d.get("pending_confirm"):
            show("G2-说取消(无token)", chat(client, advisor, "operator", s, "取消"))
            print("    预期：状态 need_more_info + 已取消话术，且不产生流水")

        print()
        print("== H. 转账完整链路：补户名 → 确认（20 万，产生流水，应触发风控事件）==")
        s = uuid.uuid4().hex
        d = show("H1-发起转账", chat(client, manager, "operator", s,
                 "帮客户阿通转账20万元，收款方户名张三，收款账号6222020200112233", ATONG_ID))
        pc = d.get("pending_confirm") or {}
        if pc:
            d2 = show("H2-确认", chat(client, manager, "operator", s, "确认", confirm_token=pc["confirm_token"]))
            print("    result:", str(d2.get("result"))[:220] if d2.get("result") else "(无 result 字段)")
        else:
            print("    !! 未出现二次确认卡片")

        print()
        print("== I. 订单状态核对（API 直接查流水，非对话）==")
        resp = client.get(
            "/api/operation/transaction/T20261208195357e75d5c04",
            headers={"Authorization": f"Bearer {advisor}"}, timeout=30,
        )
        print("    T...e75d5c04（2万申购）:", str(resp.json().get("data"))[:200])
        resp = client.get(
            "/api/operation/transaction/T202612081954076aa3d49c",
            headers={"Authorization": f"Bearer {advisor}"}, timeout=30,
        )
        print("    T...6aa3d49c（取消却执行的3万申购）:", str(resp.json().get("data"))[:200])


if __name__ == "__main__":
    main()
