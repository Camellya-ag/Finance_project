"""客服问答评测（需求 5.11、FR-102、FR-105）。真实 LLM + Milvus 检索，只读评测：归档写在回滚的事务里，不落库。

用法（在 backend/ 下；主检出之外的工作树需先 export WEALTH_ENV_FILE=<主检出>/.env）：
    .venv/Scripts/python.exe scripts/eval_customer.py            # 跑 10 题，打印正确率和错例
    .venv/Scripts/python.exe scripts/eval_customer.py --verbose  # 另外列出每题的回答和命中的来源

做法：
- 用例在 tests/rag/customer_eval_cases.json：5 道产品题、2 道政策题（只从知识库现有有效文档出题，
  每题写好关键事实和应引用的来源文件）、3 道知识库外的题（应返回兜底话术）。
- 走线上同一条链路：CustomerAgent().handle() → 意图分类 → 知识检索 → 生成或兜底；principal 用种子客户，
  归档写在永不提交的事务里，评测结束回滚（不写任何业务数据；短期记忆只写 Redis 会话键，自然过期）。
- 判定（5.11 原文）：回答包含全部关键事实、来源文件也对，才算正确。比较前把回答和事实都去掉空白；
  每个事实可有若干等价写法（fact_alternatives），命中其一即可。
- 正确率只按 7 道知识题计算（知识库外的 3 题单独报告兜底命中率）。目标 ≥ 80%。通过退出码 0，不通过 1。
"""

# ruff: noqa: E501  评测用例与错例一行一条，不折行
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import uuid
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.ai.agents.base import AgentRequest  # noqa: E402
from app.ai.agents.customer import FALLBACK_TEXT, CustomerAgent  # noqa: E402
from app.ai.rag.factory import register_default_retriever  # noqa: E402
from app.core.database import dispose_engines, get_sessionmaker  # noqa: E402
from app.core.security.principal import principal_from_user  # noqa: E402
from app.model.entities import SysUser  # noqa: E402

CASES_FILE = Path(__file__).resolve().parents[1] / "tests" / "rag" / "customer_eval_cases.json"
TARGET = 0.8
# 评测以客户身份提问（线上客服的主要使用者）；所有知识题来源都是公开文档，员工与客户召回范围相同
CUSTOMER_USERNAME = "wangjianguo"


def normalize(text: str) -> str:
    """去掉空白和 Markdown 强调符（**、*、`、_），事实比对不受排版影响。"""
    return re.sub(r"[\s*_`]+", "", text)


def fact_hit(answer: str, fact: str, alternatives: dict[str, list[str]]) -> bool:
    for variant in alternatives.get(fact, [fact]):
        if normalize(variant) in answer:
            return True
    return False


async def run(args: argparse.Namespace) -> int:
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
    register_default_retriever()
    agent = CustomerAgent()
    knowledge_ok = knowledge_total = 0
    fallback_ok = fallback_total = 0
    errors: list[str] = []

    async with get_sessionmaker()() as db:
        try:
            user = (await db.scalars(select(SysUser).where(SysUser.username == CUSTOMER_USERNAME))).first()
            if user is None:
                print(f"[FAIL] 种子客户 {CUSTOMER_USERNAME} 不存在，先运行 scripts/seed_data.py")
                return 2
            principal = principal_from_user(user)

            for i, case in enumerate(cases, 1):
                sid = f"eval-cust-{uuid.uuid4().hex[:12]}"
                req = AgentRequest(session_id=sid, message=case["question"], principal=principal, trace_id=f"eval-{case['id']}")
                reply = await agent.handle(req, db)
                text = normalize(reply.reply)
                sources = [r.get("source", "") for r in reply.source_references]

                if case["kind"] == "out_of_kb":
                    fallback_total += 1
                    hit = reply.reply.strip() == FALLBACK_TEXT or FALLBACK_TEXT in reply.reply
                    fallback_ok += hit
                    print(f"{i:>2}. [{'库外'}] {'对' if hit else '错'} {case['id']} 意图={reply.intent} {'（兜底话术）' if hit else ''}")
                    if not hit:
                        errors.append(f"{case['id']}「{case['question']}」：应返回兜底话术，实际：{reply.reply[:120]}")
                else:
                    knowledge_total += 1
                    missing = [f for f in case["facts"] if not fact_hit(text, f, case.get("fact_alternatives", {}))]
                    source_hit = case["source"] in sources
                    hit = not missing and source_hit
                    knowledge_ok += hit
                    print(f"{i:>2}. [{case['kind']}] {'对' if hit else '错'} {case['id']} 意图={reply.intent} 来源命中={'是' if source_hit else '否'}")
                    if not hit:
                        detail = []
                        if missing:
                            detail.append("缺关键事实 " + "、".join(missing))
                        if not source_hit:
                            detail.append(f"来源应为 {case['source']}，实际 {sources or '（无）'}")
                        errors.append(f"{case['id']}「{case['question']}」：{'；'.join(detail)}。回答：{reply.reply[:150]}")
                if args.verbose:
                    print(f"    回答：{reply.reply[:300]}")
                    print(f"    来源：{sources}")
        finally:
            await db.rollback()  # 归档不落地：评测只读
    await dispose_engines()

    acc = knowledge_ok / knowledge_total if knowledge_total else 0.0
    print(f"\n知识题正确率 {knowledge_ok}/{knowledge_total} = {acc:.0%}（要求 ≥ {TARGET:.0%}）")
    print(f"库外题兜底命中 {fallback_ok}/{fallback_total}（应全部兜底）")
    if errors:
        print("\n错例：")
        for e in errors:
            print(f"- {e}")
    passed = acc >= TARGET and fallback_ok == fallback_total
    print("\n结论：" + ("通过" if passed else "不通过"))
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="客服问答评测（真实 LLM + 检索，归档回滚不落库）")
    parser.add_argument("--verbose", action="store_true", help="列出每题的回答和来源")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
