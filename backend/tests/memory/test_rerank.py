# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""场景重排（FR-704）：同一组 3 条记忆，"产品推荐"和"风险研判"排第一的不同；
权重从配置读取，改权重后顺序随之变化。
"""

from __future__ import annotations

import copy

import pytest

from app.service.confidence import (
    DEFAULT_SCENE,
    get_scene_weights,
    rerank,
    timeliness,
)

pytestmark = pytest.mark.db


def _memories() -> list[dict]:
    """同一组 3 条测试记忆：老的高语义（一年前，语义 0.95）、新的低语义（刚创建，语义 0.2）、弱信号。

    产品推荐重语义（0.3）→ 老记忆排第一；风险研判重时效（0.3）→ 新记忆排第一。
    """
    return [
        {"tag": "risk_preference", "content": "保守", "confidence": 0.9, "evidence_count": 2, "conflict_count": 0, "semantic_similarity": 0.95, "age_days": 365},
        {"tag": "investment_goal", "content": "稳健增值", "confidence": 0.6, "evidence_count": 1, "conflict_count": 0, "semantic_similarity": 0.2, "age_days": 0},
        {"tag": "income_level", "content": "50-100万", "confidence": 0.4, "evidence_count": 0, "conflict_count": 1, "semantic_similarity": 0.3, "age_days": 30},
    ]


def test_first_differs_between_recommendation_and_risk_scenes():
    """FR-704 验收：同一组记忆，产品推荐重语义 → 老的高语义记忆排第一；
    风险研判重时效 → 刚创建的记忆排第一。"""
    rec = rerank(_memories(), "产品推荐")
    risk = rerank(_memories(), "风险研判")
    assert rec[0]["tag"] == "risk_preference"
    assert risk[0]["tag"] == "investment_goal"
    assert rec[0]["tag"] != risk[0]["tag"]
    # 每条都带 final_score 且在 [0, 1]
    for ranked in (rec, risk):
        assert len(ranked) == 3
        assert all(0.0 <= u["final_score"] <= 1.0 for u in ranked)
        assert [u["final_score"] for u in ranked] == sorted((u["final_score"] for u in ranked), reverse=True)


def test_weights_come_from_config():
    """场景权重从 weights.yaml 的 memory_rerank 一节读取：产品推荐重语义、风险研判重时效。"""
    weights = get_scene_weights()
    assert set(weights) >= {"产品推荐", "风险研判", "客户画像", "知识检索"}
    assert weights["产品推荐"]["semantic"] == 0.3
    assert weights["风险研判"]["timeliness"] == 0.3
    assert weights["产品推荐"]["semantic"] > weights["风险研判"]["semantic"]
    assert weights["风险研判"]["timeliness"] > weights["产品推荐"]["timeliness"]


def test_changing_weights_changes_order():
    """改权重配置后顺序随之变化：产品推荐场景把时效权重拉到 1.0 后，新的记忆排第一。"""
    custom = copy.deepcopy(get_scene_weights())
    custom["产品推荐"] = {"semantic": 0.0, "timeliness": 1.0, "accuracy": 0.0, "base": 0.0, "conflict": 0.0}
    ranked = rerank(_memories(), "产品推荐", weights=custom)
    assert ranked[0]["tag"] == "investment_goal"  # age_days=0 的最新
    # 反向：语义权重拉满，老的排第一
    custom["产品推荐"] = {"semantic": 1.0, "timeliness": 0.0, "accuracy": 0.0, "base": 0.0, "conflict": 0.0}
    ranked2 = rerank(_memories(), "产品推荐", weights=custom)
    assert ranked2[0]["tag"] == "risk_preference"


def test_unknown_scene_uses_default_weights():
    """未知场景按默认场景"知识检索"的权重（与需求伪代码一致）。"""
    weights = get_scene_weights()
    unknown = rerank(_memories(), "不存在的场景")
    default = rerank(_memories(), DEFAULT_SCENE)
    assert [u["final_score"] for u in unknown] == [u["final_score"] for u in default]
    assert "知识检索" in weights


def test_rerank_does_not_mutate_input_and_is_stable():
    """不改传入对象；同分保持原顺序。"""
    memories = _memories()
    snapshot = copy.deepcopy(memories)
    rerank(memories, "产品推荐")
    assert memories == snapshot and all("final_score" not in m for m in memories)
    tied = [
        {"tag": "b", "confidence": 0.5, "age_days": 0},
        {"tag": "a", "confidence": 0.5, "age_days": 0},
    ]
    assert [u["tag"] for u in rerank(tied, "产品推荐")] == ["b", "a"]


def test_timeliness_half_life():
    """时效项是半年半衰期指数衰减（OQ-12）：180 天剩一半，360 天剩四分之一。"""
    assert timeliness(0) == 1.0
    assert timeliness(180) == pytest.approx(0.5)
    assert timeliness(360) == pytest.approx(0.25)
