"""验收复现第二批：确认执行链路、转账 RBAC、客服边角问题。

会产生真实数据的部分已标注：2 万申购确认 1 笔、20 万转账确认 1 笔（走完整旅程必需，登记待清理清单）。
"""

from __future__ import annotations

import sys
import time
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
        customer = login(client, "atong")

        print("== A. 申购确认执行（2 万，会产生 1 条真实流水）==")
        s = uuid.uuid4().hex
        d = show("A1-发起", chat(client, advisor, "operator", s, "帮客户阿通申购XX稳健增利债券A 2万元"))
        pc = d.get("pending_confirm") or {}
        if pc:
            d2 = show("A2-回复确认", chat(client, advisor, "operator", s, "确认", confirm_token=pc["confirm_token"]))
            print("    result:", str(d2.get("result"))[:200] if d2.get("result") else "(无 result 字段)")
        else:
            print("    !! 未出现二次确认卡片")

        print()
        print("== B. 越权：理财顾问发起转账（预期被拒）==")
        s = uuid.uuid4().hex
        show("B1-顾问转账", chat(client, advisor, "operator", s, "帮客户阿通转账5万元到尾号6688的账户", ATONG_ID))

        print()
        print("== C. 客户经理转账 20 万（>5万需确认，会产生流水并应触发风控事件）==")
        s = uuid.uuid4().hex
        d = show("C1-发起转账", chat(client, manager, "operator", s, "帮客户阿通转账20万元到尾号6688的账户", ATONG_ID))
        pc = d.get("pending_confirm") or {}
        if pc:
            d2 = show("C2-回复确认", chat(client, manager, "operator", s, "确认", confirm_token=pc["confirm_token"]))
            print("    result:", str(d2.get("result"))[:200] if d2.get("result") else "(无 result 字段)")
        else:
            print("    !! 未出现二次确认卡片，reply 见上")

        print()
        print("== D. 客服边角：客户问「我的余额是多少」（系统无余额概念，观察话术）==")
        s = uuid.uuid4().hex
        show("D1-问余额", chat(client, customer, "customer", s, "我的余额是多少？", ATONG_ID))

        print()
        print("== E. 客服查询持仓（等 3 秒让份额确认落地）==")
        time.sleep(3)
        s = uuid.uuid4().hex
        d = show("E1-问持仓", chat(client, customer, "customer", s, "查询我的持仓", ATONG_ID))
        if d.get("holdings"):
            print("    holdings:", str(d["holdings"])[:200])

        print()
        print("== F. 取消二次确认（发起到 pending 后说「取消」）==")
        s = uuid.uuid4().hex
        d = show("F1-发起", chat(client, advisor, "operator", s, "帮客户阿通申购XX平衡优选混合 3万元"))
        pc = d.get("pending_confirm") or {}
        if pc:
            show("F2-取消", chat(client, advisor, "operator", s, "取消", confirm_token=pc["confirm_token"]))
            print("    （取消后不应产生流水，稍后核对）")


if __name__ == "__main__":
    main()
