"""对向量和关键词召回结果做倒数排名融合，不执行外部调用。"""

from __future__ import annotations

from collections.abc import Sequence

from app.ai.rag.contract import RetrievalHit
from app.ai.rag.retrieval.config import RRF_K

# 无切片编号的关键词窗口以正文前 80 字作为标识，避免同文档不同窗口被合并。
_KEYWORD_PREFIX_LENGTH = 80


def _same_slice(a: RetrievalHit, b: RetrievalHit) -> bool:
    """两条命中是否同一切片：较短正文完整包含在较长正文里。

    关键词窗口是从文档正文按位置截取的约 200 字片段（chunk_index 为 None），
    当窗口落在某个向量切片内部时，两者是文档里的同一段文字，只应保留一条引用。
    同一段文字也可能因为文档新旧版本同时有效而出现在不同 source_id 下，
    引用面板只关心内容，所以不按 source_id 区分。
    """
    shorter, longer = sorted((a.content.strip(), b.content.strip()), key=len)
    return bool(shorter) and shorter in longer


def dedupe_slices(hits: Sequence[RetrievalHit]) -> list[RetrievalHit]:
    """按入参顺序（融合排名）去重：同一切片只保留排名最高的一条。"""
    kept: list[RetrievalHit] = []
    for hit in hits:
        if any(_same_slice(hit, chosen) for chosen in kept):
            continue
        kept.append(hit)
    return kept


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
    融合后再按切片正文去重：关键词窗口完整落在某切片内部时视为同一切片，
    只保留融合排名最高的一条（OQ-43 引用去重）。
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
    ranked = sorted(hits.values(), key=lambda hit: -scores[_key(hit)])
    return dedupe_slices(ranked)
