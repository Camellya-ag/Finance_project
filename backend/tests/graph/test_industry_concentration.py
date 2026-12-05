"""行业集中度（表设计第六节：市值 × 行业权重）：占比合计恰好 100%，与手算一致。"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.database import get_sessionmaker
from app.model.entities import FinHoldings, FinProduct
from app.service.graph import _to_percentages, industry_concentration
from scripts.import_graph import load_mock


@pytest.mark.parametrize(
    "values",
    [
        [Decimal(1), Decimal(1), Decimal(1)],  # 三等分：33.33 × 3 差 0.01，要补上
        [Decimal("100.00")],
        [Decimal("0.01"), Decimal("99999999.99"), Decimal("3.14159")],
        [Decimal(2), Decimal(3), Decimal(7), Decimal(11), Decimal(13), Decimal(17), Decimal(19)],
    ],
)
def test_percentages_sum_to_exactly_100(values):
    ratios = _to_percentages(values)
    assert sum(ratios) == Decimal("100.00")
    assert all(r >= 0 for r in ratios)
    # 每项与精确值的差不超过 0.01 个百分点
    total = sum(values)
    for v, r in zip(values, ratios, strict=True):
        assert abs(r - v / total * 100) <= Decimal("0.01")


def test_percentages_of_empty_or_zero():
    assert _to_percentages([]) == []
    assert _to_percentages([Decimal(0), Decimal(0)]) == [Decimal("0.00")] * 2


@pytest.mark.db
async def test_every_customer_ratio_sums_to_100(graph_client, imported_graph):
    holders = sorted({r["customer_id"] for r in imported_graph.rels["INVESTS_IN"]})
    assert len(holders) >= 20
    for cid in holders:
        rows = await industry_concentration(graph_client, cid)
        assert rows, cid
        assert sum(Decimal(str(r["ratio"])) for r in rows) == Decimal("100.00"), cid
        ratios = [r["ratio"] for r in rows]
        assert ratios == sorted(ratios, reverse=True)


@pytest.mark.db
async def test_ratio_matches_hand_calculation(graph_client, imported_graph):
    """按"市值 × 行业权重"在 Python 里手算一遍，与 Cypher 结果一致（每项差不超过 0.01 个百分点）。"""
    mock = load_mock()
    cid = max({r["customer_id"] for r in imported_graph.rels["INVESTS_IN"]})
    async with get_sessionmaker()() as session:
        rows = (
            await session.execute(
                select(FinProduct.product_code, FinHoldings.current_value)
                .join(FinProduct, FinProduct.id == FinHoldings.product_id)
                .where(FinHoldings.customer_id == cid, FinHoldings.status == "持有中")
            )
        ).all()
    by_industry: dict[str, Decimal] = {}
    for code, value in rows:
        for industry, weight in mock["product_industries"][code].items():
            by_industry[industry] = by_industry.get(industry, Decimal(0)) + value * Decimal(str(weight))
    total = sum(by_industry.values())
    expected = {k: v / total * 100 for k, v in by_industry.items()}

    got = {r["industry_code"]: Decimal(str(r["ratio"])) for r in await industry_concentration(graph_client, cid)}
    assert set(got) == set(expected)
    for code, ratio in got.items():
        assert abs(ratio - expected[code]) <= Decimal("0.011"), code


@pytest.mark.db
async def test_customer_without_holdings_has_no_concentration(graph_client, imported_graph):
    holders = {r["customer_id"] for r in imported_graph.rels["INVESTS_IN"]}
    without = [c["customer_id"] for c in imported_graph.nodes["Customer"] if c["customer_id"] not in holders]
    if not without:
        pytest.skip("种子里每位客户都有持仓")
    assert await industry_concentration(graph_client, without[0]) == []
