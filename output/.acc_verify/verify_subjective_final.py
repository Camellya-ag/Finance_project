"""2026-12-09 主观分类 merge-time 纠偏后的最终复测。"""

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

from app.core.database import dispose_engines, get_sessionmaker
from app.model.entities import FinCustomerProfile

BASE = "http://127.0.0.1:8010"
OUT = Path(__file__).resolve().parent / "subjective_final_20261209.json"


async def read_units(customer_id: int) -> list[dict]:
    async with get_sessionmaker()() as db:
        profile = (
            await db.scalars(
                select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id)
            )
        ).first()
        units = list(profile.memory_units or []) if profile else []
    await dispose_engines()
    return [
        {
            "id": u.get("id"),
            "tag": u.get("tag"),
            "content": u.get("content"),
            "info_type": u.get("info_type"),
            "evidence_count": u.get("evidence_count"),
            "status": u.get("status"),
        }
        for u in units
        if u.get("tag") in ("product_preference", "risk_preference", "investment_goal", "investment_horizon", "max_loss_tolerance")
    ]


def main() -> None:
    evidence: dict = {"before": asyncio.run(read_units(77445))}

    sess = "accv_mem6_" + uuid.uuid4().hex[:8]
    with httpx.Client(base_url=BASE, timeout=180) as client:
        resp = client.post(
            "/api/auth/login",
            json={"username": "zz_d6test", "password": "Test@1234"},
            timeout=30,
        )
        token = resp.json()["data"]["access_token"]
        # 与存量单元 evidence 相同的一句，走 confirmed 合并路径，触发纠偏
        payload = client.post(
            "/api/chat",
            json={
                "agent_type": "customer",
                "session_id": sess,
                "message": "我只买债券基金，股票型我一点都不想碰",
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=180,
        ).json()
        print("reply code:", payload.get("code"))

    print("等待后台抽取 ...")
    time.sleep(40)
    evidence["session"] = sess
    evidence["after"] = asyncio.run(read_units(77445))
    print(json.dumps(evidence["after"], ensure_ascii=False, indent=1))
    OUT.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已写入", OUT)


if __name__ == "__main__":
    main()
