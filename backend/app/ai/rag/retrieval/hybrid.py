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

    带切片编号按来源及编号去重；无编号按来源及正文前 80 字去重，
    因为关键词窗口没有位置，不猜测它与哪个向量切片相同。
    同一路的重复项只按首次排名计分，保留首次出现的命中及其余弦分。
    """
    if k < 1:
        raise ValueError("RRF 的 k 必须大于 0")
    hits: dict[tuple[int, int | str], RetrievalHit] = {}
    scores: dict[tuple[int, int | str], float] = {}
    for candidates in (vector_hits, keyword_hits):
        seen: set[tuple[int, int | str]] = set()
        for rank, hit in enumerate(candidates, start=1):
            key = _key(hit)
            if key in seen:
                continue
            seen.add(key)
            hits.setdefault(key, hit)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return sorted(hits.values(), key=lambda hit: -scores[_key(hit)])
