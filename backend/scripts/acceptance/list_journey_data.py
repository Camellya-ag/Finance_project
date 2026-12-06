"""只读列出旅程、演示及测试客户的业务记录，不执行清理。"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import or_, select  # noqa: E402

from app.core.database.session import get_engine, get_sessionmaker  # noqa: E402
from app.model.entities import (  # noqa: E402
    BizWorkOrder,
    ConversationArchive,
    FinCustomerProfile,
    FinHoldings,
    FinRiskAlert,
    FinRiskAssessment,
    FinTransaction,
    SysUser,
    SysUserRole,
)

OUTPUT = Path(__file__).resolve().parents[3] / "output/05-验收/待清理数据清单.md"
CUSTOMERS = {
    "zz_d9_journey_a": 239467,
    "zz_d9_journey_b": 239468,
    "zz_d9_demo_a": 239469,
    "zz_d9_demo_b": 239470,
    "zz_d6test": 77445,
}


async def main() -> None:
    lines = ["# 待清理数据清单", "", f"只读快照：{datetime.now():%Y-%m-%d %H:%M:%S}。本脚本不删除数据。", ""]
    async with get_sessionmaker()() as db:
        for username, customer_id in CUSTOMERS.items():
            user = await db.get(SysUser, customer_id)
            if user is None or user.username != username:
                raise RuntimeError(f"账号与编号不匹配：{username} / {customer_id}")
            lines.extend([f"## {username}（{customer_id}）", "", "| 表 | 主键 | 数量 |", "| --- | --- | ---: |"])
            queries = [
                ("sys_user", select(SysUser.id).where(SysUser.id == customer_id)),
                ("sys_user_role", select(SysUserRole.id).where(SysUserRole.user_id == customer_id)),
            ]
            models = (FinCustomerProfile, FinTransaction, FinHoldings, FinRiskAssessment, FinRiskAlert, BizWorkOrder)
            for model in models:
                queries.append((model.__tablename__, select(model.id).where(model.customer_id == customer_id)))
            queries.append(("conversation_archive", select(ConversationArchive.id).where(
                or_(ConversationArchive.customer_id == customer_id, ConversationArchive.user_id == customer_id)
            )))
            for table, query in queries:
                ids = list((await db.scalars(query.order_by(None))).all())
                ids.sort()
                lines.append(f"| {table} | {', '.join(map(str, ids)) or '—'} | {len(ids)} |")
            lines.append("")
    lines.extend([
        "清单按客户编号及对话用户编号关联，其他业务表未发现这些客户的直接引用列。",
        "Redis 中的会话、通知等缓存及 JSON 内可能存在的间接引用不在此清单内；清理前应另行核查。",
        "",
    ])
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"已生成 {OUTPUT}")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
