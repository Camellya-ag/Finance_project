"""为 NL2SQL 生成业务表白名单 schema 文本。"""

from __future__ import annotations

from app import model_registry

model_registry.import_all()
from app.core.database import Base
from app.ai.nl2sql.executor import ALLOWED_TABLES

_RELATION_HINT = """
表间关联（逻辑外键，查询时请用 JOIN）：
- students.class_id → classes.id
- students.advisor_id → teachers.id
- scores.student_id → students.id
- employments.student_id → students.id
业务约定：各表 is_deleted = 1 表示未删除，默认查询应带上 is_deleted = 1。
"""


def build_nl2sql_schema_hint() -> str:
    lines = ["\n\n## 业务库 schema（仅下列表可查询）"]
    for name in sorted(ALLOWED_TABLES):
        table = Base.metadata.tables.get(name)
        if table is None:
            continue
        col_parts: list[str] = []
        for col in table.columns:
            col_parts.append(f"{col.name}({col.type})")
        lines.append(f"- {name}: " + ", ".join(col_parts))
    lines.append(_RELATION_HINT.strip())
    return "\n".join(lines)
