"""graph_mock.json 与 MySQL 产品的对应关系（表设计第六节）。前两个用例不需要 Neo4j。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.model.entities import FinProduct
from scripts.import_graph import load_mock, validate_mock


def test_mock_sizes_and_weights():
    mock = load_mock()
    assert len(mock["industries"]) == 12
    assert len(mock["markets"]) == 4
    assert len(mock["fund_managers"]) == 15
    assert len(mock["product_industries"]) == 50
    industry_codes = {i["industry_code"] for i in mock["industries"]}
    market_codes = {m["market_code"] for m in mock["markets"]}
    assert {i["market_code"] for i in mock["industries"]} <= market_codes
    for code, weights in mock["product_industries"].items():
        assert set(weights) <= industry_codes, code
        assert sum(weights.values()) == pytest.approx(1.0, abs=1e-9), code
    assert len({m["manager_id"] for m in mock["fund_managers"]}) == 15


@pytest.mark.db
async def test_mock_matches_products(db_session):
    products = list((await db_session.scalars(select(FinProduct))).all())
    validate_mock(load_mock(), products)  # 基金经理、产品编码对不上会抛 ValueError


@pytest.mark.db
async def test_validate_mock_rejects_bad_weights_and_unknown_manager(db_session):
    products = list((await db_session.scalars(select(FinProduct))).all())
    mock = load_mock()
    mock["product_industries"]["F000002"] = {"IND_FIN": 0.5, "IND_FIXED": 0.4}
    with pytest.raises(ValueError, match="权重合计"):
        validate_mock(mock, products)

    mock = load_mock()
    mock["fund_managers"][0]["name"] = "不存在的经理"
    with pytest.raises(ValueError, match="一一对应"):
        validate_mock(mock, products)
