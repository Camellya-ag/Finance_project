"""数据分析 NL2SQL 评测（需求 5.11、FR-306）。真实 LLM 生成 SQL，真实只读执行；归档写在回滚的事务里，不落库。

用法（在 backend/ 下；主检出之外的工作树需先 export WEALTH_ENV_FILE=<主检出>/.env）：
    .venv/Scripts/python.exe scripts/eval_nl2sql.py            # 跑全部用例，打印正确率和错例
    .venv/Scripts/python.exe scripts/eval_nl2sql.py --verbose  # 另外列出每题生成与参考的 SQL 和结果集

做法：
- 用例在 tests/nl2sql/nl2sql_eval_cases.json：理财顾问 5 题、内部员工 3 题（只能聚合），
  每题手写一条参考 SQL（wealth_ro 视图上）；另加 2 个内部员工"查明细应被拒"的用例单独报告。
- 走线上同一条链路：AnalystAgent().handle() → 意图分类 → 生成 SQL（执行出错修正一次）→ 校验、行范围改写、
  限行、只读执行；principal 用种子员工，归档写在永不提交的事务里，评测结束回滚（不写任何业务数据）。
- 判定（5.11 原文）：生成 SQL 的结果集与参考 SQL 一致（行数和取值相同，不要求列顺序和别名）算正确。
  参考 SQL 里的 {SCOPE_IDS} 换成该角色名下客户编号清单后，走同一条 prepare/execute 管线执行
  （行范围改写、限行同一套），两边都绕过结果缓存，保证比较的是真实执行结果。
- 行比对：同一行内不区分列顺序（按单元格取值排序后比），行与行之间按多重集合比较；
  数值按 Decimal 规约（"123.40" 与 "123.4" 相同）。
- 目标 ≥ 80%（只按 compare 类用例计）。通过退出码 0，不通过 1。
"""

# ruff: noqa: E501  评测用例与错例一行一条，不折行
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.ai.agents.analyst import AnalystAgent  # noqa: E402
from app.ai.agents.base import AgentRequest  # noqa: E402
from app.ai.nl2sql.executor import to_jsonable  # noqa: E402
from app.ai.nl2sql.pipeline import execute_prepared, prepare_sql  # noqa: E402
from app.ai.nl2sql.scope import resolve_row_scope  # noqa: E402
from app.core.database import dispose_engines, get_sessionmaker  # noqa: E402
from app.core.security.principal import principal_from_user  # noqa: E402
from app.model.entities import SysUser  # noqa: E402

CASES_FILE = Path(__file__).resolve().parents[1] / "tests" / "nl2sql" / "nl2sql_eval_cases.json"
TARGET = 0.8
AGGREGATE_REJECT_TEXT = "内部员工只能查询汇总统计，不能查看单个客户明细"


def _cell(value: Any) -> str:
    """单元格取值规约：数字按 Decimal，其余按字符串。"""
    value = to_jsonable(value)
    if value is None:
        return ""
    if isinstance(value, bool | int):
        return str(value)
    if isinstance(value, float):
        return str(Decimal(str(value)).normalize())
    text = str(value)
    try:
        return str(Decimal(text).normalize())
    except InvalidOperation:
        return text


def row_key(row: list[Any]) -> tuple[str, ...]:
    """一行不区分列顺序：单元格取值排序后的元组（列数不同自然不相等）。"""
    return tuple(sorted(_cell(v) for v in row))


def same_result(gen_rows: list[list[Any]], ref_rows: list[list[Any]]) -> bool:
    """结果集一致：行数相同，且行的多重集合相同。"""
    if len(gen_rows) != len(ref_rows):
        return False
    return sorted(row_key(r) for r in gen_rows) == sorted(row_key(r) for r in ref_rows)


async def run_reference(sql_template: str, scope_ids: tuple[int, ...], scope) -> list[list[Any]]:
    """参考 SQL 走同一条 prepare/execute 管线（行范围改写、限行、复检同一套），绕过缓存。"""
    ids = ",".join(str(i) for i in scope_ids) if scope_ids else "NULL"
    sql = sql_template.replace("{SCOPE_IDS}", ids)
    prepared = prepare_sql(sql, scope)
    result = await execute_prepared(prepared, scope, use_cache=False)
    return result.rows


async def run(args: argparse.Namespace) -> int:
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
    agent = AnalystAgent()
    compare_ok = compare_total = 0
    reject_ok = reject_total = 0
    errors: list[str] = []

    async with get_sessionmaker()() as db:
        try:
            users: dict[str, Any] = {}
            for case in cases:
                username = case["role"]
                if username not in users:
                    user = (await db.scalars(select(SysUser).where(SysUser.username == username))).first()
                    if user is None:
                        print(f"[FAIL] 种子员工 {username} 不存在，先运行 scripts/seed_data.py")
                        return 2
                    users[username] = user

            for i, case in enumerate(cases, 1):
                user = users[case["role"]]
                principal = principal_from_user(user)
                scope = await resolve_row_scope(principal, db)
                sid = f"eval-nl2sql-{uuid.uuid4().hex[:12]}"
                req = AgentRequest(session_id=sid, message=case["question"], principal=principal, trace_id=f"eval-{case['id']}")
                reply = await agent.handle(req, db)
                qr = reply.extras.get("query_result")

                if case["kind"] == "reject":
                    reject_total += 1
                    rejected = qr is None and (reply.extras.get("rejected") or AGGREGATE_REJECT_TEXT in reply.reply)
                    reject_ok += bool(rejected)
                    print(f"{i:>2}. [{case['role']}] {'对' if rejected else '错'} {case['id']} 查明细{'被拒（正确）' if rejected else '未被拒'}")
                    if not rejected:
                        errors.append(f"{case['id']}「{case['question']}」：内部员工查明细应被拒，实际回复：{reply.reply[:120]}")
                    continue

                compare_total += 1
                ref_rows = await run_reference(case["reference_sql"], scope.customer_ids, scope)
                if qr is None:
                    hit = False
                    note = "没有返回结果集（被拒或执行失败）"
                else:
                    hit = same_result(qr["rows"], ref_rows)
                    note = f"生成 {qr['total_rows']} 行 / 参考 {len(ref_rows)} 行"
                compare_ok += hit
                print(f"{i:>2}. [{case['role']}] {'对' if hit else '错'} {case['id']} 意图={reply.intent} {note}")
                if not hit:
                    gen_rows = qr["rows"] if qr else []
                    only_gen = sorted(row_key(r) for r in gen_rows)
                    only_ref = sorted(row_key(r) for r in ref_rows)
                    diff = [f"仅生成 {g}" for g in only_gen if g not in only_ref][:3] + [
                        f"仅参考 {r}" for r in only_ref if r not in only_gen
                    ][:3]
                    errors.append(
                        f"{case['id']}「{case['question']}」：{note}。"
                        f"生成 SQL：{reply.extras.get('sql') or '（无）'}；行差异：{'；'.join(diff) or '行数不同'}"
                    )
                if args.verbose:
                    print(f"    生成 SQL：{reply.extras.get('sql')}")
                    print(f"    生成结果：{qr['rows'][:5] if qr else None}")
                    print(f"    参考结果：{ref_rows[:5]}")
        finally:
            await db.rollback()  # 归档不落地：评测只读
    await dispose_engines()

    acc = compare_ok / compare_total if compare_total else 0.0
    print(f"\n结果集一致率 {compare_ok}/{compare_total} = {acc:.0%}（要求 ≥ {TARGET:.0%}）")
    print(f"查明细被拒 {reject_ok}/{reject_total}（应全部被拒）")
    if errors:
        print("\n错例：")
        for e in errors:
            print(f"- {e}")
    passed = acc >= TARGET and reject_ok == reject_total
    print("\n结论：" + ("通过" if passed else "不通过"))
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="数据分析 NL2SQL 评测（真实 LLM + 只读执行，归档回滚不落库）")
    parser.add_argument("--verbose", action="store_true", help="列出每题的 SQL 和结果集")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
