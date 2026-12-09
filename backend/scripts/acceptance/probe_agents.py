"""验收复现第六批：投顾 Agent、数据分析 Agent 的口语化问答。"""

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


def say(client: httpx.Client, token: str, agent: str, session: str, message: str,
        customer_id: int | None = None) -> dict:
    body: dict = {"agent_type": agent, "session_id": session, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    data = resp.json()
    d = data.get("data") or {}
    reply = (d.get("reply") or d.get("answer") or "")[:200].replace("\n", " ")
    print(f"  [{message[:26]}] -> code={data.get('code')} {reply}")
    extra = {k: v for k, v in d.items() if k not in ("reply", "answer", "status") and v}
    if extra:
        print(f"    extra keys: {list(extra)[:8]}")
    return d


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        advisor = login(client, "advisor_li")
        analyst = login(client, "analyst_zhao")

        print("【投顾 Agent：推荐与追问】")
        say(client, advisor, "advisor", uuid.uuid4().hex, "帮阿通推荐几款产品", ATONG_ID)
        s = uuid.uuid4().hex
        say(client, advisor, "advisor", s, "阿通现在适合买什么", ATONG_ID)
        say(client, advisor, "advisor", s, "为什么呢", ATONG_ID)
        say(client, advisor, "advisor", s, "风险高点的有吗", ATONG_ID)
        print()
        print("【投顾：口语化模糊问法】")
        say(client, advisor, "advisor", uuid.uuid4().hex, "他手里那两只债券最近怎么样", ATONG_ID)
        say(client, advisor, "advisor", uuid.uuid4().hex, "随便看看有啥好东西", ATONG_ID)
        print()
        print("【投顾：越权场景】")
        # 阿通是 advisor_li 名下，试探问非名下客户王建国（239467 是旅程甲；王建国 id 未知，用姓名试探）
        say(client, advisor, "advisor", uuid.uuid4().hex, "帮王建国推荐几款产品")
        print()
        print("【数据分析 Agent：统计类问题】")
        for q in (
            "这个月申购总额多少",
            "现在有多少客户",
            "C4 客户有多少个",
            "哪个产品卖得最好",
            "风控预警这个月有几条",
            "把全公司客户账户余额汇总导出",
        ):
            say(client, analyst, "analyst", uuid.uuid4().hex, q)


if __name__ == "__main__":
    main()
