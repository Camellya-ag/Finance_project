"""验收复现第十四批：trace 审计、知识库闭环、可疑上报、通知。"""

from __future__ import annotations

import json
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


def api(client: httpx.Client, token: str, method: str, path: str, **kw) -> tuple[int, dict]:
    resp = client.request(method, path, headers={"Authorization": f"Bearer {token}"}, timeout=60, **kw)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {"raw": resp.text[:150]}


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        customer = login(client, "atong")
        advisor = login(client, "advisor_li")
        risk = login(client, "risk_qian")
        admin = login(client, "admin")

        print("【Z1 trace 详情审计】")
        body = {"agent_type": "customer", "session_id": uuid.uuid4().hex, "message": "什么是适当性管理", "customer_id": ATONG_ID}
        resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {customer}"}, timeout=120)
        trace_id = (resp.json().get("data") or {}).get("trace_id")
        print(f"  trace_id: {trace_id}")
        if trace_id:
            code, d = api(client, customer, "GET", f"/api/chat/trace/{trace_id}")
            data = d.get("data") or {}
            print(f"  本人查询: HTTP {code} keys={list(data)[:12] if isinstance(data, dict) else '?'}")
            raw = json.dumps(data, ensure_ascii=False)
            findings = []
            for word in ("system", "SystemMessage", "Test@1234", "access_token", "prompt"):
                if word.lower() in raw.lower():
                    findings.append(word)
            print(f"  敏感词扫描: {'发现 ' + str(findings) if findings else '干净'}")
            spans = data.get("spans") or data.get("steps") or data.get("nodes") or []
            print(f"  节点数: {len(spans)}；前3个: {str(spans[:3])[:250]}")
            code, d = api(client, advisor, "GET", f"/api/chat/trace/{trace_id}")
            print(f"  他人查询: HTTP {code} code={d.get('code')}（应 403/404）")

        print()
        print("【Z2 可疑上报对话式办理（风控专员）】")
        _, d = api(client, risk, "GET", "/api/risk/alerts", params={"customer_id": ATONG_ID, "page_size": 3})
        items = (d.get("data") or {}).get("items") or []
        alert_no = items[0].get("alert_no") if items else None
        print(f"  最新预警号: {alert_no}")
        if alert_no:
            body = {"agent_type": "operator", "session_id": uuid.uuid4().hex,
                    "message": f"把预警{alert_no}做可疑上报"}
            resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {risk}"}, timeout=120)
            d2 = resp.json().get("data") or {}
            print(f"  上报: status={d2.get('status')} reply={(d2.get('reply') or '')[:130]}")

        print()
        print("【Z3 通知接口】")
        code, d = api(client, customer, "GET", "/api/notifications")
        data = d.get("data") or {}
        items = data.get("items") if isinstance(data, dict) else data
        count = len(items) if isinstance(items, list) else data
        print(f"  客户通知: HTTP {code} 条数={count if isinstance(count, int) else str(data)[:100]}")
        if isinstance(items, list) and items:
            print(f"  最新一条: {str(items[0])[:150]}")
        code, d = api(client, risk, "GET", "/api/notifications")
        data = d.get("data") or {}
        items = data.get("items") if isinstance(data, dict) else data
        print(f"  风控通知: HTTP {code} 条数={len(items) if isinstance(items, list) else '?'}")

        print()
        print("【Z4 知识库上传删除闭环（管理员）】")
        doc_key = "kb-probe-acceptance-test"
        content = "# 验收测试文档\n\n这是验收测试上传的临时文档，风评有效期为一年。"
        code, d = api(client, admin, "POST", "/api/knowledge/upload",
                      json={"doc_key": doc_key, "title": "验收测试文档", "category": "政策法规",
                            "content": content, "access_scope": "内部"})
        print(f"  上传: HTTP {code} code={d.get('code')} msg={(d.get('message') or '')[:60]}")
        if d.get("code") == 200:
            code, d = api(client, admin, "GET", "/api/knowledge/list", params={"keyword": "验收测试"})
            items = (d.get("data") or {}).get("items") or []
            print(f"  列表可见: {len(items)} 条")
            doc_id = items[0].get("id") if items else None
            if doc_id:
                code, d = api(client, admin, "DELETE", f"/api/knowledge/{doc_id}")
                print(f"  删除: HTTP {code} code={d.get('code')}")
        else:
            print(f"  （上传失败，跳过删除；详情 {str(d)[:120]}）")


if __name__ == "__main__":
    main()
