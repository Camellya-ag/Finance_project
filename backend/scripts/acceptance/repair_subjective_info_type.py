"""2026-12-09 一次性数据修复：专用测试客户 memory_units 中主观表达类标签的 info_type 纠偏。

背景：终版验收第 20 项修复前，LLM 抽取可能把偏好/目标/风险态度标成"客观事实"。
merge-time 纠偏只能修"再次被触及"的单元，这里对专用测试客户（77445 测试甲、
290425 阿通）做一次性回填，并在修复后重镜像长期层（Milvus/Neo4j/MinIO）。
种子客户与边界客户不动。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.database import dispose_engines, get_sessionmaker  # noqa: E402
from app.model.entities import FinCustomerProfile  # noqa: E402
from app.service.memory_long_term import mirror_memory_units  # noqa: E402
from app.service.profile_tags import _SUBJECTIVE_TAGS  # noqa: E402

TARGETS = [77445, 290425]


async def main() -> None:
    async with get_sessionmaker()() as db:
        for cid in TARGETS:
            profile = (
                await db.scalars(
                    select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cid)
                )
            ).first()
            if not profile or not profile.memory_units:
                print(f"客户 {cid}：无画像，跳过")
                continue
            units = list(profile.memory_units)
            fixed = []
            for unit in units:
                if (
                    unit.get("tag") in _SUBJECTIVE_TAGS
                    and unit.get("info_type") != "主观观点"
                    and unit.get("status") != "deleted"
                ):
                    unit["info_type"] = "主观观点"
                    fixed.append((unit.get("id"), unit.get("tag")))
            if fixed:
                profile.memory_units = units
                print(f"客户 {cid}：纠偏 {len(fixed)} 条 → {fixed}")
            else:
                print(f"客户 {cid}：无需纠偏")
        await db.commit()

    # 重镜像长期层，保持 Milvus/Neo4j/MinIO 与主库一致
    for cid in TARGETS:
        async with get_sessionmaker()() as db:
            profile = (
                await db.scalars(
                    select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cid)
                )
            ).first()
            units = list(profile.memory_units or []) if profile else []
        result = await mirror_memory_units(cid, units)
        print(
            f"客户 {cid} 长期层重镜像：milvus={result.get('milvus')} neo4j={result.get('neo4j')} "
            f"minio={result.get('minio')} units={result.get('units')}"
        )

    await dispose_engines()


if __name__ == "__main__":
    asyncio.run(main())
