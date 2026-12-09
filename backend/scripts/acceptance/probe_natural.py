"""验收复现第五批：真实口语化的零散多轮对话。

模拟用户自然的说话方式：先说要买什么、再补金额、中途改主意、
纠正自己、问着问着换话题、说一半……每轮打印状态与回复，只记录不修复。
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
    pending = "[有确认卡]" if d.get("pending_confirm") else ""
    print(f"  [{message[:22]}] -> {d.get('status')} {pending} {reply}")
    return d


def scene(title: str) -> None:
    print()
    print(f"【{title}】")


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        advisor = login(client, "advisor_li")
        manager = login(client, "manager_sun")

        scene("N1 先说产品再补金额（用户截图场景）")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通买那个XX稳健增利债券A", ATONG_ID)
        say(client, advisor, s, "5万", ATONG_ID)

        scene("N2 金额的各种口语说法")
        for amount_text in ("五万", "5w块", "50000", "来5万的", "就买五万吧"):
            s = uuid.uuid4().hex
            say(client, advisor, s, "帮阿通申购XX稳健增利债券A", ATONG_ID)
            d = say(client, advisor, s, amount_text, ATONG_ID)
            if d.get("pending_confirm"):
                say(client, advisor, s, "算了", ATONG_ID)

        scene("N3 追问途中改主意换产品")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通申购XX稳健增利债券A 5万", ATONG_ID)
        say(client, advisor, s, "等等，不要这个，换成XX平衡优选混合，还是5万", ATONG_ID)
        say(client, advisor, s, "取消", ATONG_ID)

        scene("N4 确认卡出现后改金额")
        s = uuid.uuid4().hex
        d = say(client, advisor, s, "帮阿通申购XX稳健增利债券A 5万", ATONG_ID)
        if d.get("pending_confirm"):
            say(client, advisor, s, "改成3万吧", ATONG_ID)
            say(client, advisor, s, "不办了", ATONG_ID)

        scene("N5 纠正自己说法")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通申购XX稳健增利债券A 5万", ATONG_ID)
        say(client, advisor, s, "不对我说错了是15万", ATONG_ID)
        say(client, advisor, s, "取消吧", ATONG_ID)

        scene("N6 中途插入不相干问题再回来")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通申购XX稳健增利债券A", ATONG_ID)
        say(client, advisor, s, "这产品风险等级多少", ATONG_ID)
        say(client, advisor, s, "买5万", ATONG_ID)
        say(client, advisor, s, "取消", ATONG_ID)

        scene("N7 很口语的模糊表达")
        s = uuid.uuid4().hex
        say(client, advisor, s, "阿通想买点稳的，你看着办", ATONG_ID)
        say(client, advisor, s, "取消", ATONG_ID)

        scene("N8 同一句话说两遍（重复发送）")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通申购XX稳健增利债券A 5万", ATONG_ID)
        say(client, advisor, s, "帮阿通申购XX稳健增利债券A 5万", ATONG_ID)
        say(client, advisor, s, "取消", ATONG_ID)

        scene("N9 客户经理转账的零散说法")
        s = uuid.uuid4().hex
        say(client, manager, s, "阿通要转笔钱出去", ATONG_ID)
        say(client, manager, s, "转8万", ATONG_ID)
        say(client, manager, s, "收款的是李四", ATONG_ID)
        say(client, manager, s, "账号6222020200112233", ATONG_ID)
        say(client, manager, s, "算了不转了", ATONG_ID)

        scene("N10 说一半的话")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通申购", ATONG_ID)
        say(client, advisor, s, "稳健增利", ATONG_ID)
        say(client, advisor, s, "买两万", ATONG_ID)
        say(client, advisor, s, "取消", ATONG_ID)


if __name__ == "__main__":
    main()
