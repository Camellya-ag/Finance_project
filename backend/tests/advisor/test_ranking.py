"""权重配置与 rank_products（FR-404、FR-405，架构 4.8）：纯函数，不连库、不连图谱。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from app.service.ranking import (
    Candidate,
    RankContext,
    WeightsConfigError,
    get_weights,
    horizon_from_text,
    load_weights,
    parse_weights,
    rank_products,
    reset_weights_cache,
    term_bucket,
    weights_path,
)


def cand(pid: int, ret: str | None, *, risk: str = "R1", ptype: str = "货币基金", term: int = 0, industries=None, held=False):
    return Candidate(
        product_id=pid,
        product_code=f"F{pid:06d}",
        product_name=f"产品{pid}",
        product_type=ptype,
        risk_level=risk,
        expected_return=None if ret is None else Decimal(ret),
        term_days=term,
        industries=industries,
        held=held,
    )


def raw_weights():
    return yaml.safe_load(weights_path().read_text(encoding="utf-8"))


# -- 权重配置 -----------------------------------------------------------------------
def test_default_weights_match_requirement():
    reset_weights_cache()
    w = get_weights()
    assert (w.graph_rag.vector_weight, w.graph_rag.graph_weight) == (0.6, 0.4)  # FR-404
    assert w.rank.default_count == 3  # FR-406
    for code, ratios in w.allocation.items():
        assert sum(ratios.values()) == 100, code
    assert w.allocation["C2"] == {"货币基金": 30, "债券": 50, "股票": 10, "现金": 10}  # FR-408 的示例比例


def test_weights_cache_is_resettable():
    reset_weights_cache()
    assert get_weights() is get_weights()
    reset_weights_cache()
    assert load_weights().version == get_weights().version


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r["graph_rag"].update(vector_weight=0.7),  # 0.7 + 0.4 ≠ 1
        lambda r: r["graph_rag"].pop("graph_weight"),
        lambda r: r["graph_rag"].update(top_k=0),
        lambda r: r["rank_products"].update(expected_return=-0.1),
        lambda r: r["rank_products"].update(default_count=0),
        lambda r: r["rank_products"].update(expected_return=0, preference_match=0, diversification=0),
        lambda r: r["allocation"]["C1"].update(现金=21),  # 合计 101
        lambda r: r["allocation"].pop("C5"),
        lambda r: r.pop("version"),
    ],
)
def test_invalid_weights_are_rejected_not_defaulted(mutate):
    raw = deepcopy(raw_weights())
    mutate(raw)
    with pytest.raises(WeightsConfigError):
        parse_weights(raw)


def test_missing_weights_file_raises_instead_of_using_defaults():
    with pytest.raises(WeightsConfigError):
        load_weights(Path(__file__).parent / "no_such_weights.yaml")


# -- rank_products ------------------------------------------------------------------
def test_empty_candidates_returns_empty():
    assert rank_products([], RankContext()) == []


def test_ranking_is_a_permutation_of_input_and_never_adds_products():
    """排序只改变顺序：输入是适当性过滤后的候选，输出不能多也不能少（先过滤后排序）。"""
    cs = [cand(1, "2.0"), cand(2, "4.0"), cand(3, "3.0")]
    out = rank_products(cs, RankContext())
    assert sorted(r.candidate.product_id for r in out) == [1, 2, 3]
    assert [r.candidate.product_id for r in out] == [2, 3, 1]  # 只有预期收益这一项：按收益降序


def test_scores_are_between_zero_and_one():
    cs = [cand(1, "2.0"), cand(2, None), cand(3, "0.0", held=True)]
    ctx = RankContext(has_open_alert=True, preferred_types=frozenset({"债券基金"}), horizon="长期")
    for r in rank_products(cs, ctx):
        assert 0.0 <= r.score <= 1.0


def test_diversification_prefers_products_outside_concentrated_industries():
    ctx = RankContext(industry_ratio={"IND_FIXED": 0.9, "IND_FIN": 0.1})
    same = cand(1, "3.0", industries={"IND_FIXED": 1.0})
    other = cand(2, "3.0", industries={"IND_SEMI": 1.0})
    out = rank_products([same, other], ctx)
    assert [r.candidate.product_id for r in out] == [2, 1]
    assert out[0].factors["diversification"] > out[1].factors["diversification"]


def test_missing_diversification_is_excluded_not_treated_as_neutral():
    """图谱不可用（industry_ratio=None）：该项缺席，其余权重放大，分数不被当成 0 或 0.5 拉低。"""
    c = cand(1, "3.0", industries={})
    with_graph = rank_products([c], RankContext(industry_ratio={}))[0]
    without_graph = rank_products([c], RankContext(industry_ratio=None))[0]
    assert without_graph.factors["diversification"] is None
    assert with_graph.factors["diversification"] == 1.0  # 没有现有持仓：完全分散
    assert without_graph.score == pytest.approx(1.0)  # 只剩预期收益这一项，且它是候选里最高的


def test_preference_match_uses_type_and_horizon():
    ctx = RankContext(preferred_types=frozenset({"债券基金"}), horizon="短期")
    bond_short = cand(1, "2.0", ptype="债券基金", term=30)
    bond_long = cand(2, "2.0", ptype="债券基金", term=720)
    stock_short = cand(3, "2.0", ptype="股票基金", term=30)
    out = {r.candidate.product_id: r.factors["preference_match"] for r in rank_products([bond_short, bond_long, stock_short], ctx)}
    assert out == {1: 1.0, 2: 0.5, 3: 0.5}


def test_alert_penalty_grows_with_risk_level_and_only_when_alert_open():
    low, high = cand(1, "3.0", risk="R1"), cand(2, "3.0", risk="R5")
    calm = {r.candidate.product_id: r.score for r in rank_products([low, high], RankContext())}
    alert = {r.candidate.product_id: r.score for r in rank_products([low, high], RankContext(has_open_alert=True))}
    assert calm[1] == calm[2]
    assert alert[1] > alert[2]
    assert alert[1] < calm[1]


def test_held_product_is_penalised():
    out = rank_products([cand(1, "3.0", held=True), cand(2, "3.0")], RankContext())
    assert [r.candidate.product_id for r in out] == [2, 1]


def test_ties_are_stable_by_return_then_id():
    out = rank_products([cand(5, "3.0"), cand(2, "3.0"), cand(9, "3.0")], RankContext())
    assert [r.candidate.product_id for r in out] == [2, 5, 9]


def test_helpers():
    assert [term_bucket(d) for d in (0, 90, 91, 365, 366)] == ["短期", "短期", "中期", "中期", "长期"]
    assert horizon_from_text("偏好中长期") == "长期"  # "中长期"里没有"中期"二字，只命中"长期"
    assert horizon_from_text("长期持有") == "长期"
    assert horizon_from_text("短期") == "短期"
    assert horizon_from_text("不确定") is None and horizon_from_text(None) is None
