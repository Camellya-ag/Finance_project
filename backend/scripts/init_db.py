"""初始化本机 MySQL（表设计第九节）：建库建表、只读库视图与应用账号、种子数据、逻辑外键巡检。

用法（在 backend/ 下）：
    .venv/Scripts/python.exe scripts/init_db.py            # wealth / wealth_ro 已存在时停止
    .venv/Scripts/python.exe scripts/init_db.py --reset    # 先确认，再删除两个库和两个应用账号后重建
    .venv/Scripts/python.exe scripts/init_db.py --no-seed  # 只建库，不写种子数据

顺序：0 检查版本与库是否存在 → 1 sql/01_schema.sql → 2 sql/02_readonly_and_accounts.sql
（用 .env 的 APP_RW_PASSWORD、NL2SQL_RO_PASSWORD 替换占位符）→ 3 seed_data.py（app_rw）
→ 3a sql/03_integrity_check.sql（每行都应为 0，否则以非零状态退出）。

- 管理员账号来自 .env 的 MYSQL_ADMIN_USER / MYSQL_ADMIN_PASSWORD，只在本脚本里使用。
- 只动 wealth、wealth_ro 两个库和 app_rw、nl2sql_ro 两个账号，不碰本机上的其他库。
- 任何口令都不打印。
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pymysql  # noqa: E402
from pymysql.converters import escape_string  # noqa: E402

from app.core.config import BACKEND_ROOT, get_settings  # noqa: E402

SQL_DIR = BACKEND_ROOT / "sql"
MIN_VERSION = (8, 0, 17)
# SQL 脚本里写死的库名和账号名；.env 与之不一致时停止，避免建出应用连不上的库
SCRIPT_DBS = ("wealth", "wealth_ro")
SCRIPT_USERS = ("app_rw", "nl2sql_ro")
ACCOUNT_HOSTS = ("localhost", "127.0.0.1")


class InitError(Exception):
    pass


# ---------------------------------------------------------------------------
# SQL 脚本拆分：按分号拆语句，跳过注释，引号内的分号不算
# ---------------------------------------------------------------------------
def split_sql(text: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    i, n = 0, len(text)
    quote: str | None = None
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote != "`" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                if i + 1 < n and text[i + 1] == quote:  # 连写两个引号是转义
                    buf.append(text[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        # -- 注释（MySQL 要求 -- 后面跟空白）与 # 注释：跳到行尾
        if (ch == "-" and text.startswith("--", i) and (i + 2 >= n or text[i + 2] in " \t\r\n")) or ch == "#":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == "/" and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            buf.append(" ")
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def render_accounts_sql(text: str, app_rw_password: str, ro_password: str) -> str:
    """替换 02 脚本里的口令占位符。口令按 SQL 字符串字面量转义；有残留占位符时报错。"""
    if not app_rw_password or not ro_password:
        raise InitError("APP_RW_PASSWORD 或 NL2SQL_RO_PASSWORD 为空，请先在 .env 中设置")
    out = text.replace("${APP_RW_PASSWORD}", escape_string(app_rw_password))
    out = out.replace("${NL2SQL_RO_PASSWORD}", escape_string(ro_password))
    left = re.findall(r"\$\{[A-Z0-9_]+\}", out)
    if left:
        raise InitError(f"02 脚本里有未替换的占位符: {sorted(set(left))}")
    return out


# ---------------------------------------------------------------------------
def _connect_admin():
    s = get_settings()
    return pymysql.connect(
        host=s.MYSQL_HOST,
        port=s.MYSQL_PORT,
        user=s.MYSQL_ADMIN_USER,
        password=s.MYSQL_ADMIN_PASSWORD.get_secret_value(),
        charset="utf8mb4",
        autocommit=True,
    )


def _execute_script(cur, statements: list[str], label: str) -> None:
    for idx, stmt in enumerate(statements, 1):
        try:
            cur.execute(stmt)
        except pymysql.MySQLError as exc:
            head = re.sub(r"\s+", " ", stmt)[:80]
            # 不把语句全文打印出来（02 里有口令）
            if "IDENTIFIED BY" in head.upper():
                head = head.split("IDENTIFIED BY")[0] + "IDENTIFIED BY ***"
            raise InitError(f"{label} 第 {idx} 条语句失败（{head} …）: {exc.args[0]}") from None


def _check_names() -> None:
    s = get_settings()
    if (s.MYSQL_DB, s.MYSQL_RO_DB) != SCRIPT_DBS or (s.APP_RW_USER, s.NL2SQL_RO_USER) != SCRIPT_USERS:
        raise InitError(
            "sql/ 下的脚本写死了库名 wealth、wealth_ro 和账号 app_rw、nl2sql_ro；"
            ".env 里的 MYSQL_DB / MYSQL_RO_DB / APP_RW_USER / NL2SQL_RO_USER 必须与之一致"
        )


def _version(cur) -> tuple[int, ...]:
    cur.execute("SELECT VERSION()")
    raw = cur.fetchone()[0]
    return tuple(int(x) for x in re.findall(r"\d+", raw)[:3])


def _existing_dbs(cur) -> list[str]:
    cur.execute(
        "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME IN (%s, %s)", SCRIPT_DBS
    )
    return sorted(r[0] for r in cur.fetchall())


def _confirm_reset(host: str, port: int) -> bool:
    print(
        f"即将在 {host}:{port} 上删除数据库 {', '.join(SCRIPT_DBS)} 和账号 {', '.join(SCRIPT_USERS)}，然后重建。"
        "库里的数据会全部丢失。"
    )
    answer = input("确认请输入 RESET：").strip()
    return answer == "RESET"


def _reset(cur) -> None:
    for db in SCRIPT_DBS:
        cur.execute(f"DROP DATABASE IF EXISTS `{db}`")
    for user in SCRIPT_USERS:
        for host in ACCOUNT_HOSTS:
            cur.execute("DROP USER IF EXISTS %s@%s", (user, host))


def _sync_account_passwords(cur) -> None:
    """02 用 CREATE USER IF NOT EXISTS：账号原本就存在时口令不会更新，这里按 .env 再设一次。"""
    s = get_settings()
    pairs = ((s.APP_RW_USER, s.APP_RW_PASSWORD), (s.NL2SQL_RO_USER, s.NL2SQL_RO_PASSWORD))
    for user, pw in pairs:
        for host in ACCOUNT_HOSTS:
            cur.execute("ALTER USER %s@%s IDENTIFIED BY %s", (user, host, pw.get_secret_value()))


def run_integrity_check() -> list[tuple[str, int]]:
    """用 app_rw 执行 03 巡检脚本，返回 (关系, 问题行数)。"""
    s = get_settings()
    conn = pymysql.connect(
        host=s.MYSQL_HOST,
        port=s.MYSQL_PORT,
        user=s.APP_RW_USER,
        password=s.APP_RW_PASSWORD.get_secret_value(),
        database=s.MYSQL_DB,
        charset="utf8mb4",
    )
    rows: list[tuple[str, int]] = []
    try:
        with conn.cursor() as cur:
            for stmt in split_sql((SQL_DIR / "03_integrity_check.sql").read_text(encoding="utf-8")):
                cur.execute(stmt)
                if cur.description:
                    rows.extend((str(r[0]), int(r[1])) for r in cur.fetchall())
    finally:
        conn.close()
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="初始化本机 MySQL 的 wealth / wealth_ro")
    parser.add_argument("--reset", action="store_true", help="库已存在时先删除再重建（会先要求确认）")
    parser.add_argument("--no-seed", action="store_true", help="不写种子数据")
    args = parser.parse_args(argv)
    s = get_settings()

    try:
        _check_names()
        conn = _connect_admin()
    except InitError as exc:
        print(f"[失败] {exc}")
        return 1
    except pymysql.MySQLError as exc:
        print(f"[失败] 无法用管理员账号连接 {s.MYSQL_HOST}:{s.MYSQL_PORT}：{exc.args[0]}")
        return 1

    try:
        with conn.cursor() as cur:
            ver = _version(cur)
            if ver < MIN_VERSION:
                print(f"[失败] MySQL 版本 {'.'.join(map(str, ver))} 低于 8.0.17")
                return 1
            print(f"[0] MySQL {'.'.join(map(str, ver))} @ {s.MYSQL_HOST}:{s.MYSQL_PORT}")

            existing = _existing_dbs(cur)
            if existing:
                if not args.reset:
                    print(f"[停止] 数据库已存在: {', '.join(existing)}。如需重建请加 --reset（会删除全部数据）。")
                    return 2
                if not _confirm_reset(s.MYSQL_HOST, s.MYSQL_PORT):
                    print("[取消] 未确认，什么也没改。")
                    return 3
                _reset(cur)
                print("[0] 已删除旧库和应用账号")

            cur.execute("SET time_zone = '+08:00'")
            _execute_script(cur, split_sql((SQL_DIR / "01_schema.sql").read_text(encoding="utf-8")), "01_schema.sql")
            cur.execute(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE'",
                (s.MYSQL_DB,),
            )
            table_count = cur.fetchone()[0]
            print(f"[1] 业务库 {s.MYSQL_DB} 与 {table_count} 张表已建好")

            accounts_sql = render_accounts_sql(
                (SQL_DIR / "02_readonly_and_accounts.sql").read_text(encoding="utf-8"),
                s.APP_RW_PASSWORD.get_secret_value(),
                s.NL2SQL_RO_PASSWORD.get_secret_value(),
            )
            _execute_script(cur, split_sql(accounts_sql), "02_readonly_and_accounts.sql")
            _sync_account_passwords(cur)
            print("[2] 只读库 wealth_ro 视图与 app_rw、nl2sql_ro 账号已建好")
    except InitError as exc:
        print(f"[失败] {exc}")
        return 1
    finally:
        conn.close()

    if not args.no_seed:
        from scripts import seed_data

        print("[3] 写入种子数据（app_rw）")
        rc = asyncio.run(seed_data.main())
        if rc != 0:
            return rc

    results = run_integrity_check()
    bad = [(rel, cnt) for rel, cnt in results if cnt != 0]
    print(f"[3a] 逻辑外键巡检 {len(results)} 项，问题 {len(bad)} 项")
    for rel, cnt in bad:
        print(f"     {rel}: {cnt}")
    if bad:
        return 1
    print("[完成] 初始化成功")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
