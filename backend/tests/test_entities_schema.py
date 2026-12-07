"""自检：ORM 映射的每一列与本机 wealth 库的 information_schema 一致（FR-002、OQ-34）。

比对项：表的集合（15 张）、列名集合（双向）、可空性、类型（类型族、长度/精度、UNSIGNED）、
主键、派生列。只读 information_schema，不改库。
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import mysql

from app.core.config import get_settings
from app.model.entities import ALL_ENTITIES, Base

pytestmark = pytest.mark.db

_DIALECT = mysql.dialect()


def _norm(column_type: str) -> str:
    """把类型串收成统一写法：小写、去空白、int 类去掉显示宽度（8.0.19 起不再显示，tinyint(1) 例外）。"""
    t = column_type.lower().strip()
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"^(bigint|int|integer|smallint|mediumint)\(\d+\)", r"\1", t)
    t = t.replace("integer", "int").replace(", ", ",")
    return t


async def _db_columns(session) -> dict[str, dict[str, dict]]:
    schema = get_settings().MYSQL_DB
    rows = (
        await session.execute(
            text(
                "SELECT TABLE_NAME, COLUMN_NAME, IS_NULLABLE, COLUMN_TYPE, COLUMN_KEY, EXTRA "
                "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = :s"
            ),
            {"s": schema},
        )
    ).all()
    out: dict[str, dict[str, dict]] = {}
    for table, col, nullable, ctype, key, extra in rows:
        out.setdefault(table, {})[col] = {
            "nullable": nullable == "YES",
            "type": _norm(ctype),
            "pk": key == "PRI",
            "extra": (extra or "").lower(),
        }
    return out


async def test_fifteen_tables_match(db_session):
    db = await _db_columns(db_session)
    orm_tables = {m.__tablename__ for m in ALL_ENTITIES}
    assert len(ALL_ENTITIES) == 15
    assert "conversation_session" in orm_tables
    assert set(Base.metadata.tables) == orm_tables
    assert set(db) == orm_tables, f"库里的表与 ORM 不一致: {set(db) ^ orm_tables}"


@pytest.mark.parametrize("model", ALL_ENTITIES, ids=lambda m: m.__tablename__)
async def test_columns_match_information_schema(db_session, model):
    db = (await _db_columns(db_session))[model.__tablename__]
    table = model.__table__
    orm_cols = {c.name: c for c in table.columns}
    assert set(orm_cols) == set(db), f"{model.__tablename__} 列名不一致: {set(orm_cols) ^ set(db)}"

    problems = []
    for name, col in orm_cols.items():
        info = db[name]
        orm_type = _norm(col.type.compile(dialect=_DIALECT))
        if orm_type != info["type"]:
            problems.append(f"{name}: 类型 ORM={orm_type} DB={info['type']}")
        if col.nullable != info["nullable"]:
            problems.append(f"{name}: 可空 ORM={col.nullable} DB={info['nullable']}")
        if col.primary_key != info["pk"]:
            problems.append(f"{name}: 主键 ORM={col.primary_key} DB={info['pk']}")
        db_generated = "stored generated" in info["extra"] or "virtual generated" in info["extra"]
        if db_generated != (col.computed is not None):
            problems.append(f"{name}: 派生列不一致 DB extra={info['extra']}")
    assert not problems, f"{model.__tablename__}: " + "; ".join(problems)
