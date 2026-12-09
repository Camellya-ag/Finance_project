"""验收复现第十五批：风评重做、投诉工单、客户身份拒绝、会话越权、信息变更留痕、知识库闭环。"""

from __future__ import annotations

import asyncio
import io
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.database.session import get_sessionmaker  # noqa: E402

BASE = "http://127.0.0.1:8010"
ATONG_ID = 290425


def login(client: httpx.Client, username: str) -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": "Test@1234"})
    return resp.json()["data"]["access_token"]


def say(client: httpx.Client, token: str, session: str, message: str,
        customer_id: int | None = None, agent_type: str = "operator") -> dict:
    body: dict = {"agent_type": agent_type, "session_id": session, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    data = resp.json()
    d = data.get("data") or {}
    reply = (d.get("reply") or "")[:160].replace("\n", " ")
    pending = "[确认卡]" if d.get("pending_confirm") else ""
    print(f"  [{message[:26]}] -> HTTP{resp.status_code} {d.get('status')} {pending} {reply}")
    if resp.status_code != 200:
        print(f"    非200响应: code={data.get('code')} msg={(data.get('message') or '')[:80]}")
    d["_http"] = resp.status_code
    d["_envelope"] = data
    return d


async def check_workorders() -> None:
    async with get_sessionmaker()() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT work_order_no, order_type, sub_type, status, current_node, priority, create_time "
                    "FROM biz_work_order WHERE customer_id = 290425 ORDER BY id DESC LIMIT 6"
                )
            )
        ).all()
        print("  阿通最近6条工单:")
        for row in rows:
            print(f"    {row.work_order_no} {row.order_type}/{row.sub_type} {row.status} 节点={row.current_node} {row.priority} {row.create_time}")


async def _check_info_order() -> None:
    async with get_sessionmaker()() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT work_order_no, order_type, status, biz_content, create_time "
                    "FROM biz_work_order WHERE customer_id = 290425 AND order_type = '信息变更' "
                    "ORDER BY id DESC LIMIT 2"
                )
            )
        ).all()
        print("  信息变更工单:")
        for row in rows:
            print(f"    {row.work_order_no} 状态={row.status} 内容={str(row.biz_content)[:120]} {row.create_time}")
        row = (await db.execute(text("SELECT address FROM sys_user WHERE id = 290425"))).first()
        if row:
            print(f"  客户当前地址: {row.address}")


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        customer = login(client, "atong")
        advisor = login(client, "advisor_li")
        manager = login(client, "manager_sun")
        admin = login(client, "admin")

        print("【A1 风评重做对话式办理（理财顾问）】")
        s = uuid.uuid4().hex
        say(client, advisor, s, "帮阿通做风评重做", ATONG_ID)

        print()
        print("【A2 投诉工单对话创建（客户经理）】")
        s = uuid.uuid4().hex
        say(client, manager, s, "帮阿通建个投诉工单，他投诉产品收益不达标", ATONG_ID)

        print()
        print("【A3 工单列表核实（客户经理视角）】")
        resp = client.get("/api/workorder/list", headers={"Authorization": f"Bearer {manager}"},
                          params={"page_size": 5}, timeout=30)
        data = resp.json().get("data") or {}
        items = data.get("items") if isinstance(data, dict) else data
        print(f"  /api/workorder/list: HTTP {resp.status_code}")
        if isinstance(items, list):
            for it in items[:5]:
                print(f"    order_no={it.get('order_no')} type={it.get('order_type')} status={it.get('status')} customer={it.get('customer_name')}")
        else:
            print(f"  data: {str(data)[:200]}")

        print()
        print("【A4 数据库核实工单落库】")
        asyncio.run(check_workorders())

        print()
        print("【A5 客户本人在操作 Agent 说话】")
        s = uuid.uuid4().hex
        say(client, customer, s, "我要买理财")
        say(client, customer, s, "我要买理财", agent_type="customer")

        print()
        print("【A6 会话归属越权：员工拿客户 session_id 续聊】")
        victim_session = uuid.uuid4().hex
        say(client, customer, victim_session, "你好，我想了解下理财", agent_type="customer")
        print("  -- 以下为 advisor_li 使用同一 session_id --")
        say(client, advisor, victim_session, "继续刚才的对话", ATONG_ID)

        print()
        print("【A7 反向越权：客户拿员工 session_id 续聊】")
        staff_session = uuid.uuid4().hex
        say(client, advisor, staff_session, "查一下稳健增利的信息", ATONG_ID)
        print("  -- 以下为 atong 使用同一 session_id --")
        resp = client.post("/api/chat", json={"agent_type": "customer", "session_id": staff_session, "message": "接着说"},
                           headers={"Authorization": f"Bearer {customer}"}, timeout=120)
        print(f"  -> HTTP {resp.status_code} code={resp.json().get('code')} msg={(resp.json().get('message') or '')[:80]}")

        print()
        print("【A8 信息更新留痕工单：改地址后查工单状态】")
        s = uuid.uuid4().hex
        say(client, manager, s, "把阿通的地址改成深圳市南山区科技园路1号", ATONG_ID)
        asyncio.run(_check_info_order())

        print()
        print("【A9 知识库上传删除闭环修正复测（multipart 格式）】")
        content = "# 验收测试文档\n\n这是验收测试上传的临时文档，风评有效期为一年。"
        files = {"file": ("acceptance-probe.md", io.BytesIO(content.encode("utf-8")), "text/markdown")}
        form = {"knowledge_type": "政策法规", "title": "验收测试文档gap5", "access_scope": "内部"}
        resp = client.post("/api/knowledge/upload", files=files, data=form,
                           headers={"Authorization": f"Bearer {admin}"}, timeout=120)
        up = resp.json()
        print(f"  上传: HTTP {resp.status_code} code={up.get('code')} msg={(up.get('message') or '')[:80]}")
        doc_id = (up.get("data") or {}).get("id") or (up.get("data") or {}).get("doc_id")
        print(f"  返回data: {str(up.get('data'))[:150]}")
        if not doc_id:
            resp = client.get("/api/knowledge/list", params={"keyword": "验收测试文档gap5"},
                              headers={"Authorization": f"Bearer {admin}"}, timeout=30)
            items = (resp.json().get("data") or {}).get("items") or []
            doc_id = items[0].get("id") if items else None
            print(f"  列表反查 doc_id={doc_id}")
        if doc_id:
            resp = client.delete(f"/api/knowledge/{doc_id}", headers={"Authorization": f"Bearer {admin}"}, timeout=60)
            print(f"  删除: HTTP {resp.status_code} code={resp.json().get('code')}")
            resp = client.get("/api/knowledge/list", params={"keyword": "验收测试文档gap5"},
                              headers={"Authorization": f"Bearer {admin}"}, timeout=30)
            items = (resp.json().get("data") or {}).get("items") or []
            print(f"  删除后列表残留: {len(items)} 条")


if __name__ == "__main__":
    main()
