"""阻断项修复后的端到端实测（2026-12-09）。证据输出到 stdout，JSON 存到 output/.acc_verify/。"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

import httpx

BASE = "http://127.0.0.1:8010"
OUT = Path(__file__).resolve().parent
evidence: dict = {}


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
    reply = (d.get("reply") or d.get("answer") or "")[:300].replace("\n", " ")
    print(f"  [{agent}:{message[:30]}] code={data.get('code')} {reply}")
    return d


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        customer = login(client, "zz_d6test")
        advisor = login(client, "advisor_li")
        analyst = login(client, "analyst_zhao")
        risk = login(client, "risk_qian")

        print("== 1. 转人工 ==")
        sess = "accv_handoff_" + uuid.uuid4().hex[:8]
        d = say(client, customer, "customer", sess, "我要转人工")
        evidence["handoff"] = {"reply": d.get("reply"), "handoff": d.get("handoff"), "session": sess}

        print("== 2. 投顾融合分数（不传 customer_id，自然语言识别测试甲） ==")
        sess = "accv_advisor_" + uuid.uuid4().hex[:8]
        d = say(client, advisor, "advisor", sess, "给客户测试甲推荐3款稳健型产品")
        recs = d.get("recommendations") or []
        evidence["fusion"] = {
            "session": sess,
            "count": len(recs),
            "items": [
                {k: r.get(k) for k in ("product_id", "product_name", "vector_score", "graph_score", "fusion_score")}
                for r in recs
            ],
        }
        for item in evidence["fusion"]["items"]:
            print("   ", item)

        print("== 3. 规则台账 ==")
        resp = client.get("/api/risk/rules", headers={"Authorization": f"Bearer {risk}"})
        print("   status:", resp.status_code)
        data = resp.json().get("data") or {}
        items = data.get("items") or []
        print("   total:", data.get("total"), "rule_version:", data.get("rule_version"))
        for it in items[:3]:
            print("   ", it.get("rule_id"), it.get("name"), it.get("risk_level"), "enabled:", it.get("enabled"))
        evidence["rule_ledger"] = {"status": resp.status_code, "total": data.get("total"),
                                   "version": data.get("rule_version"),
                                   "sample": items[:3], "ids": [i.get("rule_id") for i in items]}

        print("== 4. 业务操作只读查询 ==")
        for msg in ("查询测试甲的持仓", "查询测试甲的交易记录", "测试甲的客户资料"):
            sess = "accv_op_" + uuid.uuid4().hex[:8]
            d = say(client, advisor, "operator", sess, msg)
            op = d.get("op_result") or {}
            evidence.setdefault("operator", []).append({"message": msg, "reply": (d.get("reply") or "")[:200],
                                                        "op_keys": list(op)[:5], "outcome": d.get("outcome")})

        print("== 5. 数据分析上季度收益率 ==")
        sess = "accv_ana_" + uuid.uuid4().hex[:8]
        d = say(client, analyst, "analyst", sess, "上季度理财产品总收益率是多少？")
        evidence["analyst_return"] = {"session": sess, "reply": (d.get("reply") or "")[:400],
                                      "sql": (d.get("sql") or "")[:400] if d.get("sql") else None}
        if d.get("sql"):
            print("   sql:", (d["sql"])[:200].replace("\n", " "))
        sess2 = "accv_ana2_" + uuid.uuid4().hex[:8]
        d2 = say(client, analyst, "analyst", sess2, "现在持有中的客户有多少个")
        evidence["analyst_normal"] = {"session": sess2, "reply": (d2.get("reply") or "")[:300]}

    OUT.joinpath("evidence_20261209.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf8")
    print("evidence saved")


if __name__ == "__main__":
    main()
