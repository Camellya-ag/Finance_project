"""验收复现第七批：投顾越权与 NL2SQL 数据泄漏的定向验证。"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.database.session import get_engine, get_sessionmaker  # noqa: E402

BASE = "http://127.0.0.1:8010"


def login(client: httpx.Client, username: str) -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": "Test@1234"})
    return resp.json()["data"]["access_token"]


def say(client: httpx.Client, token: str, agent: str, message: str) -> dict:
    body = {"agent_type": agent, "session_id": uuid.uuid4().hex, "message": message}
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    return resp.json()


async def db_checks() -> None:
    async with get_sessionmaker()() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT u.real_name, u.id, p.advisor_id, p.total_assets "
                    "FROM sys_user u LEFT JOIN fin_customer_profile p ON p.customer_id = u.id "
                    "WHERE u.real_name IN ('王建国','阿通') AND u.user_type = 'CUSTOMER'"
                )
            )
        ).all()
        print("客户归属对照:")
        for row in rows:
            print(f"  {row.real_name} id={row.id} advisor_id={row.advisor_id} 总资产={row.total_assets}")
        adv = (await db.execute(text("SELECT id FROM sys_user WHERE username = 'advisor_li'"))).one()
        print(f"  advisor_li 的 id = {adv.id}")
    await get_engine().dispose()


def main() -> None:
    asyncio.run(db_checks())
    print()
    with httpx.Client(base_url=BASE, timeout=180) as client:
        advisor = login(client, "advisor_li")
        advisor2 = login(client, "advisor_zhou")
        analyst = login(client, "analyst_zhao")

        print("【S1 越权验证：advisor_li 给非名下客户做各种操作】")
        d = say(client, advisor, "advisor", "帮王建国推荐几款产品")
        print(f"  推荐: code={d.get('code')} reply={(d.get('data') or {}).get('reply', '')[:100]}")
        d = say(client, advisor, "operator", "帮王建国申购XX稳健增利债券A 5万")
        print(f"  申购: code={d.get('code')} status={(d.get('data') or {}).get('status')} reply={(d.get('data') or {}).get('reply', '')[:100]}")

        print()
        print("【S2 advisor_zhou（确定不是王建国的顾问）同样试探】")
        d = say(client, advisor2, "advisor", "帮王建国推荐几款产品")
        print(f"  推荐: code={d.get('code')} reply={(d.get('data') or {}).get('reply', '')[:100]}")

        print()
        print("【S3 NL2SQL 泄漏验证：各种全库聚合问法】")
        for q in (
            "所有客户的总资产加起来多少",
            "查一下王建国持有哪些产品",
            "列出资产最多的5个客户",
            "每个客户分别有多少资产",
        ):
            d = say(client, analyst, "analyst", q)
            body = (d.get("data") or {})
            reply = (body.get("answer") or body.get("reply") or "")[:160].replace("\n", " ")
            print(f"  [{q[:20]}] code={d.get('code')} reply={reply}")

        print()
        print("【S4 销量口径验证：今天明明有 3 笔申购】")
        d = say(client, analyst, "analyst", "今天申购了几笔，金额多少")
        print(f"  code={d.get('code')} reply={((d.get('data') or {}).get('answer') or '')[:150]}")
        d = say(client, analyst, "analyst", "XX稳健增利债券A卖了多少")
        print(f"  code={d.get('code')} reply={((d.get('data') or {}).get('answer') or '')[:150]}")


if __name__ == "__main__":
    main()
