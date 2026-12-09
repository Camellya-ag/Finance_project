"""2026-12-09 第二轮修复的运行态实测：来源字段、版本化缓存、长期记忆、加权分、融合分。"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

import httpx
from sqlalchemy import select

from app.ai.tools.neo4j_tool import Neo4jClient
from app.core.config import get_settings
from app.core.database import dispose_engines, get_sessionmaker
from app.core.storage.minio_storage import MinioStorage
from app.model.entities import FinCustomerProfile
from app.service.memory_long_term import MemoryMilvusMirror

BASE = "http://127.0.0.1:8010"
OUT = Path(__file__).resolve().parent / "evidence_round2_20261209.json"
evidence: dict = {}


def login(client: httpx.Client, username: str) -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": "Test@1234"}, timeout=30)
    resp.raise_for_status()
    return resp.json()["data"]["access_token"]


def chat(client: httpx.Client, token: str, agent: str, session: str, message: str,
         customer_id: int | None = None) -> tuple[dict, dict]:
    body: dict = {"agent_type": agent, "session_id": session, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = client.post("/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=180)
    payload = resp.json()
    return payload, payload.get("data") or {}


async def db_memory(customer_id: int) -> dict:
    async with get_sessionmaker()() as db:
        profile = (
            await db.scalars(
                select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id)
            )
        ).first()
        units = list(profile.memory_units or []) if profile else []
    return {
        "units": [
            {
                "id": u.get("id"),
                "tag": u.get("tag"),
                "content": u.get("content"),
                "info_type": u.get("info_type"),
                "evidence_count": u.get("evidence_count"),
                "confidence": u.get("confidence"),
                "status": u.get("status"),
            }
            for u in units
        ],
        "profile_version": profile.profile_version if profile else None,
    }


async def long_term_counts(customer_id: int, unit_id: str | None) -> dict:
    s = get_settings()
    milvus = MemoryMilvusMirror(s)
    rows = await asyncio.to_thread(
        milvus.client.query,
        collection_name=milvus.collection,
        filter=f"customer_id == {customer_id}",
        output_fields=["unit_id", "tag", "status"],
        limit=100,
    )
    neo4j = Neo4jClient.from_settings()
    graph = await neo4j.read(
        "MATCH (c:Customer {customer_id: $cid})-[:HAS_MEMORY]->(m:MemoryUnit) "
        "RETURN count(m) AS total",
        cid=customer_id,
    )
    out = {"milvus": len(rows), "neo4j": graph[0]["total"] if graph else 0}
    if unit_id:
        key = f"{s.MEMORY_MINIO_PREFIX.strip('/')}/{customer_id}/{unit_id}.json"
        try:
            raw = await MinioStorage.from_settings().get_bytes(key)
            out["minio"] = {"key": key, "bytes": len(raw)}
        except Exception as exc:  # noqa: BLE001
            out["minio"] = {"key": key, "error": type(exc).__name__}
    return out


async def collect_memory(customer_id: int) -> tuple[dict, dict]:
    """一次事件循环内读完画像与三处长期存储，避免异步引擎跨 loop。"""
    memory = await db_memory(customer_id)
    target = next(
        (u for u in memory["units"] if u["tag"] == "investment_amount" and "3000" in str(u["content"])),
        None,
    )
    long_term = await long_term_counts(customer_id, target["id"] if target else None)
    await dispose_engines()
    return memory, {"target": target, "long_term": long_term}


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        customer = login(client, "zz_d6test")
        advisor = login(client, "advisor_li")
        risk = login(client, "risk_qian")

        print("== 1. RAG 来源字段 ==")
        resp = client.post(
            "/api/knowledge/search",
            json={"query": "稳健增利债券A的起投金额", "collection": "product"},
            headers={"Authorization": f"Bearer {customer}"},
        )
        data = resp.json().get("data") or {}
        results = data.get("results") or []
        evidence["knowledge_search"] = {
            "status": resp.status_code,
            "degraded": data.get("degraded"),
            "first": results[0] if results else None,
            "fields": sorted(results[0]) if results else [],
        }
        print("  status:", resp.status_code, "fields:", evidence["knowledge_search"]["fields"])

        print("== 2. 画像版本化缓存 ==")
        resp = client.get("/api/profile/77445", headers={"Authorization": f"Bearer {advisor}"})
        payload = resp.json().get("data") or {}
        version = payload.get("profile_version")
        evidence["profile_cache"] = {"status": resp.status_code, "profile_version": version}
        print("  status:", resp.status_code, "version:", version)

        print("== 3. 长期记忆与主客观分类（客户原话两轮） ==")
        sess = "accv_mem3_" + uuid.uuid4().hex[:8]
        replies = []
        for _ in range(2):
            payload, d = chat(client, customer, "customer", sess, "我每月打算拿3000元做基金定投")
            replies.append((payload.get("code"), (d.get("reply") or "")[:80]))
        print("  replies:", replies)
        time.sleep(35)  # 等后台抽取 + 长期镜像
        evidence["memory"] = {"session": sess, "replies": replies}

        print("== 4. 投顾融合分与记忆召回链路 ==")
        sess = "accv_adv3_" + uuid.uuid4().hex[:8]
        payload, d = chat(client, advisor, "advisor", sess, "给客户测试甲推荐3款稳健型产品")
        recs = d.get("recommendations") or []
        trace_id = payload.get("trace_id")
        trace_spans = []
        if trace_id:
            tr = client.get(f"/api/chat/trace/{trace_id}", headers={"Authorization": f"Bearer {advisor}"})
            spans = (tr.json().get("data") or {}).get("spans") or []
            trace_spans = [s.get("name") for s in spans]
        evidence["advisor"] = {
            "code": payload.get("code"),
            "count": len(recs),
            "items": [
                {k: r.get(k) for k in ("product_name", "vector_score", "graph_score", "fusion_score")}
                for r in recs
            ],
            "trace_id": trace_id,
            "spans": trace_spans,
        }
        print("  recs:", evidence["advisor"]["items"])
        print("  spans:", trace_spans)

        print("== 5. 风控加权分 ==")
        resp = client.post(
            "/api/risk/monitor",
            json={
                "customer_id": 239467,
                "transaction_type": "转账",
                "direction": "转出",
                "amount": "500000",
                "counterparty_account": "6222000000080001",
                "counterparty_region": "开曼群岛",
            },
            headers={"Authorization": f"Bearer {risk}"},
            timeout=60,
        )
        data = resp.json().get("data") or {}
        alert = data.get("alert") or {}
        evidence["risk"] = {
            "status": resp.status_code,
            "hits": [h.get("rule_id") for h in data.get("hits") or []],
            "alert": {
                k: alert.get(k) for k in ("alert_no", "alert_level", "confidence", "score", "score_detail")
            },
        }
        print("  status:", resp.status_code, "hits:", evidence["risk"]["hits"])
        print("  alert:", evidence["risk"]["alert"])

    memory, long_term = asyncio.run(collect_memory(77445))
    evidence["memory"].update(long_term)
    evidence["memory"]["units_sample"] = memory["units"][:12]
    evidence["memory"]["profile_version"] = memory["profile_version"]
    print("  target:", long_term["target"])
    print("  long_term:", long_term["long_term"])

    OUT.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("saved:", OUT)


if __name__ == "__main__":
    main()
