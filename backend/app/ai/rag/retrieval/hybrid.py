"""对向量和关键词召回结果做倒数排名融合，不执行外部调用。"""

from __future__ import annotations

from collections.abc import Sequence

from app.ai.rag.contract import RetrievalHit
from app.ai.rag.retrieval.config import RRF_K

# 无切片编号的关键词窗口以正文前 80 字作为标识，避免同文档不同窗口被合并。
_KEYWORD_PREFIX_LENGTH = 80


def _key(hit: RetrievalHit) -> tuple[int, int | str]:
    if hit.chunk_index is not None:
        return hit.source_id, hit.chunk_index
    return hit.source_id, hit.content[:_KEYWORD_PREFIX_LENGTH]


def rrf_fuse(
    vector_hits: Sequence[RetrievalHit], keyword_hits: Sequence[RetrievalHit], *, k: int = RRF_K
) -> list[RetrievalHit]:
    """按各路排名累加 RRF 分数；相同分数保持首次出现顺序。

    同来源有向量切片时，关键词的分数合入该来源向量排名最高的切片；
    没有向量切片时，关键词窗口按来源和正文前 80 字去重。
    不同向量切片保留，同一路重复项只按首次排名计分。
    """
    if k < 1:
        raise ValueError("RRF 的 k 必须大于 0")
    hits: dict[tuple[int, int | str], RetrievalHit] = {}
    scores: dict[tuple[int, int | str], float] = {}
    best_vector: dict[int, tuple[int, int | str]] = {}
    for candidates, is_keyword in ((vector_hits, False), (keyword_hits, True)):
        seen: set[tuple[int, int | str]] = set()
        for rank, hit in enumerate(candidates, start=1):
            key = best_vector.get(hit.source_id, _key(hit)) if is_keyword else _key(hit)
            if key in seen:
                continue
            seen.add(key)
            if not is_keyword:
                best_vector.setdefault(hit.source_id, key)
            hits.setdefault(key, hit)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return sorted(hits.values(), key=lambda hit: -scores[_key(hit)])
