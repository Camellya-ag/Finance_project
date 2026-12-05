"""GraphRAG 与纯 RAG 对比（需求 5.11、FR-404）。可重复运行，只读，不改任何数据，不打印密钥。

用法（在 backend/ 下；主检出之外的工作树需先 export WEALTH_ENV_FILE=<主检出>/.env）：
    .venv/Scripts/python.exe scripts/compare_graphrag.py              # 真实 LLM + Milvus + Neo4j
    .venv/Scripts/python.exe scripts/compare_graphrag.py --evidence-only   # 不调用 LLM，只比检索到的证据
    .venv/Scripts/python.exe scripts/compare_graphrag.py --verbose    # 列出每题的标准答案和漏掉的实体

做法：
- 5 个关系类问题和手写 Cypher 在 tests/advisor/graphrag_cases.json；标准答案运行时用 Cypher 现查（只读）。
- 纯 RAG：只用向量检索（产品集合 TopK 5）得到的资料片段，交给 LLM 回答。
- GraphRAG：实体识别 → Neo4j 多跳查询 + 同一份向量检索，按融合权重排序后交给 LLM（同一个提示词模板、同一个模型）。
- 计分：回答里提到几个标准答案里的实体（实体名去掉"XX"前缀也算提到）。同时给出"证据层"的计数
  （检索到的证据文本里出现几个标准实体），LLM 不可用时用它判定。
- 验收：GraphRAG 每题不少于纯 RAG，且至少 3 题更多。通过退出码 0，不通过 1，数据不全 2。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.ai.llm.client import get_llm_client  # noqa: E402
from app.ai.prompts import advisor as prompts  # noqa: E402
from app.ai.rag.contract import ALL_SCOPES, get_retriever  # noqa: E402
from app.ai.rag.factory import register_default_retriever  # noqa: E402
from app.ai.tools.neo4j_tool import close_neo4j, get_neo4j  # noqa: E402
from app.core.database import dispose_engines, get_sessionmaker  # noqa: E402
from app.core.mask import PlaceholderMasker  # noqa: E402
from app.model.entities import SysUser  # noqa: E402
from app.service.graph_rag import GraphRAG, format_evidence  # noqa: E402

CASES_FILE = Path(__file__).resolve().parents[1] / "tests" / "advisor" / "graphrag_cases.json"
_PREFIX = "XX"  # 种子里产品名统一的前缀，回答里常省略


def mentioned(text: str, entity: str) -> bool:
    """回答（或证据）里是否提到该实体：全名或去掉 XX 前缀的名称。"""
    core = entity[len(_PREFIX) :] if entity.startswith(_PREFIX) else entity
    return entity in text or (len(core) >= 2 and core in text)


def count_hits(text: str, expected: list[str]) -> list[str]:
    """回答里提到了标准答案里的哪些实体（去重）。"""
    return [e for e in dict.fromkeys(expected) if mentioned(text, e)]


@dataclass
class CaseResult:
    id: str
    kind: str
    question: str
    expected: list[str]
    rag_answer: str = ""
    graph_answer: str = ""
    rag_answer_hits: list[str] = field(default_factory=list)
    graph_answer_hits: list[str] = field(default_factory=list)
    rag_evidence_hits: list[str] = field(default_factory=list)
    graph_evidence_hits: list[str] = field(default_factory=list)
    rag_degraded: list[str] = field(default_factory=list)  # 向量检索重试后仍降级的原因


def judge(results: list[CaseResult], *, use_answers: bool) -> tuple[bool, int, int]:
    """返回 (是否通过, 不少于的题数, 更多的题数)。"""
    not_fewer = more = 0
    for r in results:
        g = len(r.graph_answer_hits if use_answers else r.graph_evidence_hits)
        v = len(r.rag_answer_hits if use_answers else r.rag_evidence_hits)
        not_fewer += g >= v
        more += g > v
    return not_fewer == len(results) and more >= 3, not_fewer, more


async def _retrieve(question: str, attempts: int = 3):
    """向量检索；Embedding 或 Milvus 偶发超时转了关键词降级时重试，避免纯 RAG 因网络抖动被不公平地压低。"""
    for _ in range(attempts):
        rag = await get_retriever().retrieve(question, collection="product", access_scopes=ALL_SCOPES)
        if not rag.degraded:
            break
    return rag


async def _answer(question: str, evidence: str, notice: str | None, names: list[str]) -> str:
    system = prompts.COMPARE_SYSTEM.format(
        question=question, evidence=evidence or "（没有查到相关证据）", notice=notice or "无"
    )
    res = await get_llm_client().chat(
        [{"role": "system", "content": system}, {"role": "user", "content": question}],
        masker=PlaceholderMasker(),
        customer_names=names,
    )
    return res.content.strip()


async def run(args: argparse.Namespace) -> int:
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
    register_default_retriever()
    graph = get_neo4j()
    results: list[CaseResult] = []
    async with get_sessionmaker()() as db:
        for case in cases:
            users = {
                label: (await db.scalars(select(SysUser).where(SysUser.username == name))).first()
                for label, name in case["customers"].items()
            }
            if any(u is None for u in users.values()):
                print(f"[SKIP] {case['id']}：种子客户不存在，先运行 scripts/seed_data.py")
                return 2
            params = {label: u.id for label, u in users.items() if u is not None}
            expected = [r["e"] for r in await graph.read(case["cypher"], **params)]
            if not expected:
                print(f"[FAIL] {case['id']}：手写 Cypher 没有查到标准答案，数据与题目不符")
                return 2
            names = [u.real_name for u in users.values() if u is not None and u.real_name]
            res = CaseResult(case["id"], case["kind"], case["question"], expected)

            # 纯 RAG：只有向量片段
            rag = await _retrieve(case["question"])
            res.rag_degraded = list(rag.degraded)
            rag_evidence = "\n".join(f"[{i}] 资料《{h.source}》：{h.content[:600]}" for i, h in enumerate(rag.hits, 1))
            res.rag_evidence_hits = count_hits(rag_evidence, expected)

            # GraphRAG：图谱多跳事实 + 同一份向量检索，融合排序
            gr = await GraphRAG().retrieve(
                db, case["question"], hint_customer_ids=tuple(params.values()), trace_id="compare-graphrag"
            )
            graph_evidence = format_evidence(gr.evidence)
            res.graph_evidence_hits = count_hits(graph_evidence, expected)

            if not args.evidence_only:
                res.rag_answer = await _answer(case["question"], rag_evidence, None, names)
                res.graph_answer = await _answer(case["question"], graph_evidence, gr.notice, names)
                res.rag_answer_hits = count_hits(res.rag_answer, expected)
                res.graph_answer_hits = count_hits(res.graph_answer, expected)
            results.append(res)
    await close_neo4j()
    await dispose_engines()
    return report(results, args)


def report(results: list[CaseResult], args: argparse.Namespace) -> int:
    use_answers = not args.evidence_only
    print("| 题 | 类型 | 标准答案实体数 | 纯 RAG（回答/证据） | GraphRAG（回答/证据） |")
    print("| --- | --- | --- | --- | --- |")
    for r in results:
        rag_a = str(len(r.rag_answer_hits)) if use_answers else "-"
        graph_a = str(len(r.graph_answer_hits)) if use_answers else "-"
        print(
            f"| {r.id} | {r.kind} | {len(set(r.expected))} | "
            f"{rag_a}/{len(r.rag_evidence_hits)} | {graph_a}/{len(r.graph_evidence_hits)} |"
        )
    ok, not_fewer, more = judge(results, use_answers=use_answers)
    basis = "回答" if use_answers else "证据"
    print(
        f"\n判定依据：{basis}层。GraphRAG 不少于纯 RAG 的题数 {not_fewer}/{len(results)}，"
        f"更多的题数 {more}（要求每题不少于、至少 3 题更多）"
    )
    print("结果：" + ("通过" if ok else "不通过"))
    if args.verbose:
        for r in results:
            standard = "、".join(dict.fromkeys(r.expected))
            print(f"\n## {r.id} {r.question}\n标准答案（{len(set(r.expected))}）：{standard}")
            if use_answers:
                print(f"纯 RAG 回答命中 {r.rag_answer_hits}：{r.rag_answer}")
                print(f"GraphRAG 回答命中 {r.graph_answer_hits}：{r.graph_answer}")
            print(f"证据层命中：纯 RAG {r.rag_evidence_hits}；GraphRAG {r.graph_evidence_hits}")
            if r.rag_degraded:
                print(f"注意：向量检索重试后仍降级 {r.rag_degraded}（转关键词检索）")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="GraphRAG 与纯 RAG 对比（需求 5.11）")
    parser.add_argument("--evidence-only", action="store_true", help="不调用 LLM，只比较检索到的证据")
    parser.add_argument("--verbose", action="store_true", help="列出标准答案、回答和命中的实体")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
