"""同一产品的向量与图谱评分合成及降级。"""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from app.ai.rag.contract import RetrievalResult
from app.service.graph_rag import Entities, GraphRAG, GraphRAGResult, ProductEntity, _Fact
from tests.chat.conftest import make_hit


async def test_fusion_scores_match_product_and_weights(retriever, monkeypatch):
    hit = replace(make_hit(score=0.8), content="XX稳健增利债券A的产品说明")
    entities = Entities(products=[ProductEntity(10, "F1", "XX稳健增利债券A")])
    facts = [_Fact("该产品属于金融行业", ("XX稳健增利债券A",), 1,
                   {"product_id": 10, "product_name": "XX稳健增利债券A"})]
    rag = GraphRAG()
    monkeypatch.setattr(rag, "graph_facts", AsyncMock(return_value=facts))
    retriever.result = RetrievalResult(hits=[hit])
    result = await rag.retrieve_for_entities("产品", GraphRAGResult(entities=entities, evidence=[]))
    vector = next(e for e in result.evidence if e.source == "vector")
    assert vector.ref["matched_product_ids"] == [10]
    assert vector.ref["vector_score"] == pytest.approx(0.8)
    assert vector.ref["graph_score"] == pytest.approx(1.0)
    assert vector.ref["fusion_score"] == pytest.approx(0.6 * 0.8 + 0.4)


async def test_keyword_only_does_not_claim_vector_score(retriever, monkeypatch):
    rag = GraphRAG()
    monkeypatch.setattr(rag, "graph_facts", AsyncMock(return_value=[]))
    retriever.result = RetrievalResult(hits=[replace(make_hit(score=0.9), chunk_index=None)])
    result = await rag.retrieve_for_entities("产品", GraphRAGResult(entities=Entities(), evidence=[]))
    assert result.evidence[0].ref["vector_score"] == 0
