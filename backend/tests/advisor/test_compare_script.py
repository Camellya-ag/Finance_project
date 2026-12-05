"""GraphRAG 与纯 RAG 对比脚本（FR-404、需求 5.11）：计数与判定逻辑、用例文件完整性。纯内存，不联网。

真实对比（真实 LLM、Milvus、Neo4j）用 scripts/compare_graphrag.py 运行，结果见开发纪要。
"""

from __future__ import annotations

import json

from scripts.compare_graphrag import CASES_FILE, CaseResult, count_hits, judge, mentioned


def test_mentioned_accepts_full_name_or_name_without_prefix():
    assert mentioned("持有 XX货币市场基金", "XX货币市场基金")
    assert mentioned("持有货币市场基金", "XX货币市场基金")  # 回答里常省略 XX 前缀
    assert not mentioned("持有货币基金", "XX货币市场基金")
    assert mentioned("属于金融行业", "金融")


def test_count_hits_deduplicates_and_ignores_unmentioned():
    expected = ["XX短债优选债券A", "XX稳健增利债券C", "XX短债优选债券A"]
    assert count_hits("还管理短债优选债券A", expected) == ["XX短债优选债券A"]
    assert count_hits("", expected) == []


def _res(g: int, v: int) -> CaseResult:
    r = CaseResult("Q", "k", "q", ["e"] * 3)
    r.graph_answer_hits = ["e"] * g
    r.rag_answer_hits = ["e"] * v
    r.graph_evidence_hits = ["e"] * g
    r.rag_evidence_hits = ["e"] * v
    return r


def test_judge_requires_not_fewer_everywhere_and_more_in_three():
    ok, not_fewer, more = judge([_res(2, 0), _res(1, 0), _res(3, 1), _res(1, 1), _res(2, 2)], use_answers=True)
    assert (ok, not_fewer, more) == (True, 5, 3)
    ok, _, more = judge([_res(2, 0), _res(1, 0), _res(1, 1), _res(1, 1), _res(2, 2)], use_answers=True)
    assert not ok and more == 2  # 只有 2 题更多
    ok, not_fewer, _ = judge([_res(2, 0), _res(1, 0), _res(3, 1), _res(1, 2), _res(2, 1)], use_answers=True)
    assert not ok and not_fewer == 4  # 有一题 GraphRAG 更少
    assert judge([_res(1, 0)] * 5, use_answers=False)[0] is True  # 证据层同样适用


def test_cases_file_has_five_relational_questions_with_hand_written_cypher():
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
    assert [c["id"] for c in cases] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    for c in cases:
        assert c["question"] and c["kind"] and c["cypher"].lstrip().startswith("MATCH")
        assert " AS e" in c["cypher"]  # 标准答案列固定叫 e
        assert not any(w in c["cypher"].upper() for w in ("CREATE", "MERGE", "DELETE", "SET ", "REMOVE"))  # 只读
        for label in c["customers"]:
            assert f"${label}" in c["cypher"]
