"""启动前环境自检（架构第五节、NFR-06）。只读，不改任何东西，不打印任何口令。

用法（在 backend/ 下）：
    .venv/Scripts/python.exe scripts/check_env.py

检查项：Python 版本；仓库根 .env 与必填键；JWT_SECRET 长度；本机 MySQL 版本、业务库 16 张表、
只读库 8 个视图、会话时区；Redis、Milvus、Neo4j、MinIO 连通；应用端口是否空闲；
LLM 与 Embedding 的 Key 是否已配置（实际调用一次在 D2 接入 LLM 客户端后加上）。
"""

from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import dotenv_values  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.config.settings import ENV_FILE  # noqa: E402

REQUIRED_KEYS = (
    "MYSQL_HOST", "MYSQL_PORT", "MYSQL_DB", "MYSQL_RO_DB",
    "APP_RW_USER", "APP_RW_PASSWORD", "NL2SQL_RO_USER", "NL2SQL_RO_PASSWORD",
    "JWT_SECRET", "NEO4J_PASSWORD", "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY",
)
LATER_KEYS = ("DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY")

_results: list[tuple[str, str, str]] = []

# 表数以 sql/01_schema.sql 为准：10 张核心表 + 4 张 RBAC + conversation_session（OQ-42）
# + customer_handoff（OQ-58）。加表时同步改这里和 01_schema.sql。
EXPECTED_TABLES = 16


def _report(level: str, item: str, detail: str = "") -> None:
    _results.append((level, item, detail))
    print(f"[{level:4s}] {item}" + (f"：{detail}" if detail else ""))


async def _check_mysql() -> None:
    from app.core.database import get_engine, get_ro_engine

    s = get_settings()
    try:
        async with get_engine().connect() as conn:
            ver = (await conn.execute(text("SELECT VERSION()"))).scalar_one()
            tz = (await conn.execute(text("SELECT @@session.time_zone"))).scalar_one()
            n_tables = (
                await conn.execute(
                    text(
                        "SELECT COUNT(*) FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA = :s AND TABLE_TYPE = 'BASE TABLE'"
                    ),
                    {"s": s.MYSQL_DB},
                )
            ).scalar_one()
        nums = tuple(int(x) for x in ver.split("-")[0].split(".")[:3])
        _report("OK" if nums >= (8, 0, 17) else "FAIL", "MySQL 版本", f"{ver}（要求 8.0.17 及以上）")
        _report("OK" if tz == "+08:00" else "FAIL", "会话时区", tz)
        _report(
            "OK" if n_tables == EXPECTED_TABLES else "FAIL",
            f"业务库 {s.MYSQL_DB} 表数",
            f"{n_tables}（应为 {EXPECTED_TABLES}）",
        )
    except Exception as exc:  # noqa: BLE001
        _report("FAIL", "app_rw 连接业务库", f"{type(exc).__name__}；先运行 scripts/init_db.py")
    try:
        async with get_ro_engine().connect() as conn:
            n_views = (
                await conn.execute(
                    text("SELECT COUNT(*) FROM information_schema.VIEWS WHERE TABLE_SCHEMA = :s"), {"s": s.MYSQL_RO_DB}
                )
            ).scalar_one()
        _report("OK" if n_views == 8 else "FAIL", f"只读库 {s.MYSQL_RO_DB} 视图数", f"{n_views}（应为 8）")
    except Exception as exc:  # noqa: BLE001
        _report("FAIL", "nl2sql_ro 连接只读库", type(exc).__name__)


async def _check_components() -> None:
    from app.service.health import check_all

    components, reasons = await check_all()
    for name in ("redis", "milvus", "neo4j", "minio"):
        state = components[name]
        _report("OK" if state == "up" else "FAIL", f"{name} 连通", reasons.get(name, ""))


def _check_port() -> None:
    s = get_settings()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.5)
    try:
        busy = sock.connect_ex((s.APP_HOST, s.APP_PORT)) == 0
    finally:
        sock.close()
    if busy:
        _report("WARN", f"端口 {s.APP_HOST}:{s.APP_PORT}", "已被占用（若不是本应用，请改 APP_PORT 或停掉占用者）")
    else:
        _report("OK", f"端口 {s.APP_HOST}:{s.APP_PORT}", "空闲")


async def _main() -> int:
    from app.core.database import close_redis, dispose_engines

    ok_py = sys.version_info >= (3, 12)
    _report("OK" if ok_py else "FAIL", "Python 版本", sys.version.split()[0] + "（要求 3.12 及以上）")

    if not ENV_FILE.exists():
        _report("FAIL", ".env", f"{ENV_FILE} 不存在，参考 backend/.env.example 创建")
    env = dotenv_values(ENV_FILE) if ENV_FILE.exists() else {}
    missing = [k for k in REQUIRED_KEYS if not env.get(k)]
    _report("OK" if not missing else "FAIL", ".env 必填项", "缺少 " + ", ".join(missing) if missing else "齐全")
    later = [k for k in LATER_KEYS if not env.get(k)]
    if later:
        _report("WARN", "LLM / Embedding Key", "未配置 " + ", ".join(later) + "（D2 起需要）")

    try:
        get_settings().require_jwt_secret()
        _report("OK", "JWT_SECRET", "已配置")
    except RuntimeError as exc:
        _report("FAIL", "JWT_SECRET", str(exc))

    try:
        await _check_mysql()
        await _check_components()
    finally:
        await dispose_engines()
        await close_redis()
    _check_port()

    fails = [r for r in _results if r[0] == "FAIL"]
    print(f"\n自检完成：{len(fails)} 项失败，{sum(r[0] == 'WARN' for r in _results)} 项提醒。")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
