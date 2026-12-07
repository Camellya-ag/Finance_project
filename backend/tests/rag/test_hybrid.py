"""混合检索的 RRF 融合规则。"""

from __future__ import annotations

import pytest

from app.ai.rag.contract import RetrievalHit
from app.ai.rag.retrieval.hybrid import rrf_fuse


def hit(source_id: int, chunk_index: int | None = 0, content: str = "正文", score: float | None = 0.8) -> RetrievalHit:
    return RetrievalHit(content, score, "文件", source_id, "标题", "faq", chunk_index)


@pytest.mark.parametrize(
    ("vectors", "keywords", "expected"),
    [
        ([hit(1), hit(2)], [hit(2), hit(3)], [2, 1, 3]),
        ([hit(1), hit(2)], [], [1, 2]),
        ([], [hit(2), hit(1)], [2, 1]),
        ([], [], []),
        ([hit(1), hit(1), hit(2)], [hit(2)], [2, 1]),
    ],
)
def test_rrf_order_and_dedup(vectors, keywords, expected):
    assert [item.source_id for item in rrf_fuse(vectors, keywords)] == expected


def test_chunk_identity_and_keyword_prefix():
    items = [hit(1, 0), hit(1, 1), hit(1, None, "甲" * 80 + "一", None), hit(1, None, "甲" * 80 + "二", None), hit(1, None, "乙", None)]
    result = rrf_fuse(items, [])
    assert result == [items[0], items[1], items[2], items[4]]


def test_vector_score_preserved_and_rerank_score_defaults_to_none():
    vector = hit(1, score=0.83)
    keyword = hit(1, score=None)
    result = rrf_fuse([vector], [keyword])
    assert result == [vector]
    assert result[0].score == 0.83
    assert result[0].rerank_score is None


def test_keyword_boosts_best_ranked_vector_for_same_source():
    vector1 = hit(1, 0, "首个切片", 0.9)
    vector2 = hit(1, 1, "第二切片", 0.8)
    other = hit(2, 0, "其他", 0.85)
    windows = [hit(1, None, "关键词窗口一", None), hit(1, None, "关键词窗口二", None)]
    result = rrf_fuse([other, vector1, vector2], windows)
    assert result == [vector1, other, vector2]
    assert result[0].score == 0.9


def test_keyword_only_windows_keep_distinct_prefixes():
    windows = [hit(1, None, "甲", None), hit(1, None, "乙", None), hit(1, None, "甲", None)]
    assert rrf_fuse([], windows) == windows[:2]


def test_k_is_configurable_and_must_be_positive():
    assert rrf_fuse([hit(1)], [hit(2), hit(1)], k=1)[0].source_id == 1
    with pytest.raises(ValueError):
        rrf_fuse([], [], k=0)
