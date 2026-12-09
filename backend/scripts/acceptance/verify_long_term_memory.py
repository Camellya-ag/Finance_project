"""长期记忆三处落库实测（FR-701）：Milvus / Neo4j / MinIO 各查一次。

用法：在 backend/ 下
    .venv/Scripts/python.exe scripts/acceptance/verify_long_term_memory.py [customer_id]

只读业务库；会写长期记忆镜像（Milvus fin_memory_collection、Neo4j MemoryUnit、MinIO memory/），
这是验收要证明的落库行为。证据 JSON 输出到 output/.acc_verify/long_term_memory_20261209.json。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import select

from app.ai.tools.neo4j_tool import Neo4jClient
from app.core.config import get_settings
from app.core.database import dispose_engines, get_sessionmaker
from app.core.storage.minio_storage import MinioStorage
from app.model.entities import FinCustomerProfile
from app.service.memory_long_term import MemoryMilvusMirror, mirror_memory_units

OUT = Path(__file__).resolve().parents[3] / "output" / ".acc_verify" / "long_term_memory_20261209.json"


async def main(customer_id: int) -> None:
    s = get_settings()
    async with get_sessionmaker()() as db:
        profile = (
            await db.scalars(
                select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id)
            )
        ).first()
        units = list(profile.memory_units or []) if profile else []
    active = [u for u in units if isinstance(u, dict) and u.get("status") == "active"]
    print(f"customer={customer_id} units={len(units)} active={len(active)}")
    if not active:
        raise SystemExit("该客户没有 active 记忆单元，先跑一轮记忆抽取再验")

    result = await mirror_memory_units(customer_id, active)
    print("mirror:", json.dumps(result, ensure_ascii=False))

    milvus = MemoryMilvusMirror(s)
    rows = await asyncio.to_thread(
        milvus.client.query,
        collection_name=milvus.collection,
        filter=f"customer_id == {customer_id}",
        output_fields=["unit_id", "tag", "status"],
        limit=100,
    )
    neo4j = Neo4jClient.from_settings()
    graph_rows = await neo4j.read(
        "MATCH (c:Customer {customer_id: $cid})-[:HAS_MEMORY]->(m:MemoryUnit) "
        "RETURN count(m) AS total, collect(m.unit_id)[0..3] AS sample",
        cid=customer_id,
    )
    storage = MinioStorage.from_settings()
    first_key = f"{s.MEMORY_MINIO_PREFIX.strip('/')}/{customer_id}/{active[0]['id']}.json"
    raw = await storage.get_bytes(first_key)
    evidence = {
        "customer_id": customer_id,
        "mirror": result,
        "milvus": {"collection": milvus.collection, "count": len(rows), "sample": rows[:3]},
        "neo4j": graph_rows[0] if graph_rows else {},
        "minio": {"key": first_key, "bytes": len(raw)},
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2, default=str))
    await dispose_engines()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 77445))
