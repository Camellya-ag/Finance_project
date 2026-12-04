"""产品列表与详情（API 2.6、1.1）与产品种子脚本（表设计第十节）。写入都在回滚的事务里。"""

from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal

import pytest

from scripts.seed_products import PRODUCT_TYPES, PRODUCTS, seed_products, validate_products
from tests.conftest import login
from tests.suitability.conftest import uid

pytestmark = pytest.mark.db

LIST = "/api/product/list"


@pytest.fixture
async def cust_h(client, world, redis_clean):
    return {"Authorization": f"Bearer {await login(client, 't_cust1')}"}


@pytest.fixture
async def three(factory):
    """三个名称里带同一随机标记的产品，用关键字把测试数据和库里的种子隔开。"""
    tag = f"KW{uid()}"
    a = await factory.product(
        "R2", product_name=f"{tag}债券", product_type="债券基金", fund_manager="测试经理",
        expected_return=Decimal("4.5000"), min_amount=Decimal("1000.00"), term_days=0,
        nav=Decimal("1.234500"), nav_date=date(2026, 12, 3),
        purchase_fee_rate=Decimal("0.0800"), redeem_fee_rate=Decimal("0.1000"),
    )
    b = await factory.product("R4", product_name=f"{tag}股票", product_type="股票基金")
    c = await factory.product("R4", status="暂停", product_name=f"{tag}股票暂停", product_type="股票基金")
    return tag, a, b, c


async def test_list_filters_and_paging(client, cust_h, three):
    tag, a, b, c = three
    data = (await client.get(LIST, params={"keyword": tag}, headers=cust_h)).json()["data"]
    assert set(data) == {"items", "total", "page", "page_size"}
    assert data["total"] == 3 and [i["id"] for i in data["items"]] == [a.id, b.id, c.id]

    page1 = (await client.get(LIST, params={"keyword": tag, "page_size": 2}, headers=cust_h)).json()["data"]
    page2 = (await client.get(LIST, params={"keyword": tag, "page_size": 2, "page": 2}, headers=cust_h)).json()["data"]
    assert (page1["total"], len(page1["items"]), page1["page"], page1["page_size"]) == (3, 2, 1, 2)
    assert [i["id"] for i in page2["items"]] == [c.id]

    def ids(**params):
        return client.get(LIST, params={"keyword": tag, **params}, headers=cust_h)

    assert [i["id"] for i in (await ids(risk_level="R4")).json()["data"]["items"]] == [b.id, c.id]
    assert [i["id"] for i in (await ids(status="暂停")).json()["data"]["items"]] == [c.id]
    assert [i["id"] for i in (await ids(product_type="债券基金")).json()["data"]["items"]] == [a.id]
    got = (await ids(product_type="股票基金", risk_level="R4", status="在售")).json()["data"]["items"]
    assert [i["id"] for i in got] == [b.id]


async def test_keyword_matches_code_and_manager_and_escapes_wildcards(client, cust_h, three):
    tag, a, _, _ = three
    by_code = (await client.get(LIST, params={"keyword": a.product_code}, headers=cust_h)).json()["data"]
    assert [i["id"] for i in by_code["items"]] == [a.id]
    by_mgr = (await client.get(LIST, params={"keyword": "测试经理"}, headers=cust_h)).json()["data"]
    assert a.id in [i["id"] for i in by_mgr["items"]]
    for wildcard in ("%", "_", f"{tag}%股票"):
        d = (await client.get(LIST, params={"keyword": wildcard}, headers=cust_h)).json()["data"]
        assert d["total"] == 0, wildcard


async def test_amounts_are_strings(client, cust_h, three):
    _, a, b, _ = three
    item = (await client.get(f"/api/product/{a.id}", headers=cust_h)).json()["data"]
    assert item["min_amount"] == "1000.00"
    assert item["nav"] == "1.234500"
    assert item["expected_return"] == "4.5000"
    assert item["purchase_fee_rate"] == "0.0800" and item["redeem_fee_rate"] == "0.1000"
    assert item["nav_date"] == "2026-12-03"
    assert item["fund_manager"] == "测试经理" and item["risk_level"] == "R2" and item["status"] == "在售"
    assert item["update_time"].endswith("+08:00")
    # 默认值的列也是字符串，空值为 null
    other = (await client.get(f"/api/product/{b.id}", headers=cust_h)).json()["data"]
    assert other["min_amount"] == "0.00" and other["purchase_fee_rate"] == "0.0000"
    assert other["nav"] is None and other["expected_return"] is None


async def test_detail_404_and_bad_params(client, cust_h):
    assert (await client.get(f"/api/product/{2**62}", headers=cust_h)).status_code == 404
    assert (await client.get("/api/product/0", headers=cust_h)).status_code == 400
    assert (await client.get(LIST, params={"risk_level": "R6"}, headers=cust_h)).status_code == 400
    assert (await client.get(LIST, params={"status": "下架"}, headers=cust_h)).status_code == 400
    assert (await client.get(LIST, params={"product_type": "QDII"}, headers=cust_h)).status_code == 400
    assert (await client.get(LIST, params={"page_size": 101}, headers=cust_h)).status_code == 400


async def test_all_roles_can_view_and_anonymous_cannot(client, world, redis_clean, three):
    _, a, _, _ = three
    for key in ("cust1", "advisor1", "manager1", "risk", "admin"):
        h = {"Authorization": f"Bearer {await login(client, f't_{key}')}"}
        assert (await client.get(f"/api/product/{a.id}", headers=h)).status_code == 200, key
        assert (await client.get(LIST, headers=h)).status_code == 200, key
    assert (await client.get(LIST)).status_code == 401


# ---------------------------------------------------------------- 种子脚本
def test_seed_distribution():
    validate_products()
    assert len(PRODUCTS) == 50
    assert {p["product_type"] for p in PRODUCTS} == set(PRODUCT_TYPES)
    on_sale = Counter(p["risk_level"] for p in PRODUCTS if p["status"] == "在售")
    assert all(on_sale[r] >= 5 for r in ("R1", "R2", "R3", "R4", "R5"))
    assert on_sale["R5"] >= 1  # 客户 A 买 R5 被拦截的演示
    status = Counter(p["status"] for p in PRODUCTS)
    assert (status["暂停"], status["到期"]) == (2, 2)
    managers = {p["fund_manager"] for p in PRODUCTS if p["fund_manager"]}
    assert 12 <= len(managers) <= 18
    for p in PRODUCTS:
        assert p["nav"].as_tuple().exponent == -6  # 净值 6 位小数
        assert p["expected_return"] > 0


def test_validate_products_rejects_bad_distribution():
    broken = [dict(p) for p in PRODUCTS]
    for p in broken:
        if p["risk_level"] == "R5":
            p["status"] = "暂停"
    with pytest.raises(ValueError):
        validate_products(broken)


async def test_seed_products_idempotent(db_session):
    await seed_products(db_session)
    second = await seed_products(db_session)
    assert second == {"inserted": 0, "updated": 0, "unchanged": 50}
