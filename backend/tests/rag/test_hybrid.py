"""混合检索的 RRF 融合规则。"""

from __future__ import annotations

import pytest

from app.ai.rag.contract import RetrievalHit
from app.ai.rag.retrieval.hybrid import dedupe_slices, rrf_fuse


def hit(source_id: int, chunk_index: int | None = 0, content: str | None = None, score: float | None = 0.8) -> RetrievalHit:
    # 正文默认带 source_id：跨文档去重按内容判断，不同来源的正文必须互不相同
    content = f"正文{source_id}-{chunk_index}" if content is None else content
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
    # 去重按正文包含关系判断，这里用互不包含的正文，避免合成重复字符造成误包含。
    items = [
        hit(1, 0),
        hit(1, 1),
        hit(1, None, "交易日十五点前提交申购申请按当日净值确认份额。", None),
        hit(1, None, "赎回申请一般在三个工作日内到账，遇节假日顺延。", None),
        hit(1, None, "市场有风险，投资须谨慎。", None),
    ]
    result = rrf_fuse(items, [])
    assert len(result) == 5
    assert result[0] == items[0]  # 向量切片第一名的分数最高，两个窗口的分都合给它
    assert items[1] in result
    assert items[4] in result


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


def test_keyword_window_inside_vector_chunk_is_deduped():
    """关键词窗口完整落在向量切片内部时视为同一切片，只保留排名最高的一条。"""
    chunk = "甲" * 100 + "核心内容" + "乙" * 200  # 向量切片正文
    window = "核心内容" + "乙" * 180  # 关键词窗口是该切片内部的一段
    vector = hit(1, 0, chunk, 0.81)
    keyword = hit(1, None, window, None)
    result = rrf_fuse([vector], [keyword])
    assert result == [vector]


def test_keyword_window_spanning_two_chunks_is_kept():
    """窗口跨出切片边界时不算同一切片，两条都保留。"""
    vector = hit(1, 0, "本基金收益分配方式为现金分红。", 0.8)
    # 窗口从切片中段开始、超出切片范围：两个方向都不构成包含关系
    keyword = hit(1, None, "方式为现金分红。投资者可在申购时另行约定分红方式。", None)
    assert dedupe_slices([vector, keyword]) == [vector, keyword]


def test_dedupe_across_documents_with_identical_content():
    """不同文档正文相同也视为同一切片：引用面板按内容去重，不重复展示同一段文字。"""
    a = hit(1, 0, "相同的正文", 0.8)
    b = hit(2, 0, "相同的正文", 0.8)
    assert dedupe_slices([a, b]) == [a]


def test_dedupe_keeps_highest_rank():
    """保留排名最高（最靠前）的一条。"""
    first = hit(1, 0, "甲" * 300, 0.9)
    later = hit(1, None, "甲" * 200, None)
    assert dedupe_slices([first, later]) == [first]
    assert dedupe_slices([later, first]) == [later]
