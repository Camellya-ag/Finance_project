"""验收复现第十一批：赎回链路、信息更新、工单创建意图。"""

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
    reply = (d.get("reply") or "")[:150].replace("\n", " ")
    pending = "[确认卡]" if d.get("pending_confirm") else ""
    print(f"  [{message[:24]}] -> {d.get('status')} {pending} {reply}")
    return d


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        advisor = login(client, "advisor_li")
        manager = login(client, "manager_sun")

        print("【W1 赎回：零散的口语说法】")
        s = uuid.uuid4().hex
        say(client, advisor, s, "阿通想赎回那个稳健增利", ATONG_ID)
        say(client, advisor, s, "赎1000份", ATONG_ID)
        say(client, advisor, s, "算了", ATONG_ID)

        print()
        print("【W2 赎回大额：超过 1 万份需确认（阿通持有 14713 份）】")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通赎回XX稳健增利债券A 12000份", ATONG_ID)
        say(client, advisor, s, "取消", ATONG_ID)

        print()
        print("【W3 赎回超过持有份额（持仓 14713，赎 20000）】")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通赎回XX稳健增利债券A 20000份", ATONG_ID)
        say(client, advisor, s, "取消", ATONG_ID)

        print()
        print("【W4 赎回没持有的产品（XX可转债精选债券）】")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通赎回XX可转债精选债券 100份", ATONG_ID)
        say(client, advisor, s, "取消", ATONG_ID)

        print()
        print("【W5 客户经理赎回（应被拒：赎回归理财顾问）】")
        s = uuid.uuid4().hex
        say(client, manager, s, "帮阿通赎回XX稳健增利债券A 100份", ATONG_ID)

        print()
        print("【W6 信息更新：改手机号】")
        s = uuid.uuid4().hex
        say(client, manager, s, "阿通换手机号了，改成13800001234", ATONG_ID)
        say(client, manager, s, "取消", ATONG_ID)

        print()
        print("【W7 信息更新：理财顾问改地址（应被拒：归客户经理）】")
        s = uuid.uuid4().hex
        say(client, advisor, s, "把阿通的地址改成深圳市南山区", ATONG_ID)

        print()
        print("【W8 信息更新：非法手机号】")
        s = uuid.uuid4().hex
        say(client, manager, s, "阿通手机号改成12345", ATONG_ID)

        print()
        print("【W9 产品查询意图】")
        s = uuid.uuid4().hex
        say(client, advisor, s, "查一下XX稳健增利债券A的信息", ATONG_ID)
        say(client, advisor, s, "稳健增利现在收益率多少", ATONG_ID)


if __name__ == "__main__":
    main()
