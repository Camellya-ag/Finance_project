"""推荐流水线（FR-405、FR-406、FR-209）：先过滤后排序、客户 A/B 的验收口径、数量与理由、降级。

用已提交的种子客户（OQ-50 后 seed 的 customer_a 指王建国：C4；customer_b 指陈秀兰：C1）；写库（改产品状态、风评有效期、插入预警）都在回滚的事务里。
需要真实 Neo4j 的用例依赖 graph_client，连不上时 skip；Neo4j 不可用的降级用 broken_neo4j，不需要真实 Neo4j。
"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.core.exceptions import BizCode, BusinessError, NotFoundError
from app.model.entities import FinCustomerProfile, FinProduct, FinRiskAlert
from app.service import graph as graph_svc
from app.service import recommendation as rec_mod
from app.service.recommendation import recommend
from app.service.suitability import SuitabilityService, today_bj

pytestmark = pytest.mark.db


async def assert_all_suitable(db, customer_id, recs):
    """推荐结果里的每一款都过 SuitabilityService.check（唯一判定点）。"""
    for r in recs:
        res = await SuitabilityService.check(customer_id, r.product_id, db)
        assert res.is_suitable, (r.product_name, r.risk_level, res.reason_code)


# -- 验收口径 -----------------------------------------------------------------------
async def test_customer_b_c1_only_gets_r1(db_session, seed, graph_client):
    out = await recommend(db_session, seed.customer_b)
    assert out.risk_level_code == "C1"
    assert len(out.recommendations) == 3  # 默认 3 款
    assert {r.risk_level for r in out.recommendations} == {"R1"}
    await assert_all_suitable(db_session, seed.customer_b, out.recommendations)
    assert out.degraded == []


async def test_customer_a_c4_has_no_r5(db_session, seed, graph_client):
    out = await recommend(db_session, seed.customer_a, count=10)
    assert out.risk_level_code == "C4"
    assert len(out.recommendations) == 10
    assert "R5" not in {r.risk_level for r in out.recommendations}
    await assert_all_suitable(db_session, seed.customer_a, out.recommendations)


async def test_every_recommendation_passes_check_even_without_graph(db_session, seed, broken_neo4j):
    for cid in (seed.customer_a, seed.customer_b):
        out = await recommend(db_session, cid, count=10, client=broken_neo4j)
        assert out.recommendations
        await assert_all_suitable(db_session, cid, out.recommendations)


# -- 先过滤后排序 -------------------------------------------------------------------
async def test_filter_runs_first_and_ranking_only_sees_suitable_candidates(db_session, seed, monkeypatch, broken_neo4j):
    calls: dict[str, list] = {"filter": [], "rank": []}
    original_filter = SuitabilityService.filter_suitable
    original_rank = rec_mod.rank_products

    async def spy_filter(customer_id, product_ids, db):
        passed = await original_filter(customer_id, product_ids, db)
        calls["filter"].append((customer_id, list(product_ids), passed))
        return passed

    def spy_rank(candidates, ctx, weights=None):
        calls["rank"].append([c.product_id for c in candidates])
        return original_rank(candidates, ctx, weights)

    monkeypatch.setattr(SuitabilityService, "filter_suitable", staticmethod(spy_filter))
    monkeypatch.setattr(rec_mod, "rank_products", spy_rank)

    out = await recommend(db_session, seed.customer_b, client=broken_neo4j)
    assert len(calls["filter"]) == 1 and len(calls["rank"]) == 1
    _, all_ids, passed = calls["filter"][0]
    assert len(all_ids) == 50 and 0 < len(passed) < len(all_ids)
    assert calls["rank"][0] == passed  # 进入排序的恰好是通过的那批
    levels = {p.id: p.risk_level for p in (await db_session.scalars(select(FinProduct))).all()}
    assert {levels[i] for i in calls["rank"][0]} == {"R1"}  # C1 客户的候选里没有任何 R2 及以上
    assert out.filtered_out == len(all_ids) - len(passed)


async def test_graph_suitable_for_is_never_used_to_filter(db_session, seed, monkeypatch, broken_neo4j):
    async def boom(*_a, **_k):
        raise AssertionError("推荐流水线不能读图谱的 SUITABLE_FOR")

    monkeypatch.setattr(graph_svc, "suitable_products_for_customer", boom)
    out = await recommend(db_session, seed.customer_b, client=broken_neo4j)
    assert out.recommendations
    assert "graph_suitable_products" not in {c["tool"] for c in out.tool_calls}


# -- 数量与说明 ---------------------------------------------------------------------
async def test_fewer_than_count_returns_only_suitable_and_says_so(db_session, seed, broken_neo4j):
    r1 = (await db_session.scalars(select(FinProduct).where(FinProduct.risk_level == "R1").order_by(FinProduct.id))).all()
    keep = [r1[0].id, r1[1].id]
    await db_session.execute(
        update(FinProduct).where(FinProduct.risk_level == "R1", FinProduct.id.not_in(keep)).values(status="暂停")
    )
    out = await recommend(db_session, seed.customer_b, client=broken_neo4j)
    assert sorted(r.product_id for r in out.recommendations) == sorted(keep)
    assert out.shortage_note and "只有 2 款" in out.shortage_note


async def test_count_parameter_and_default(db_session, seed, broken_neo4j):
    assert len((await recommend(db_session, seed.customer_a, client=broken_neo4j)).recommendations) == 3
    assert len((await recommend(db_session, seed.customer_a, 5, client=broken_neo4j)).recommendations) == 5
    assert len((await recommend(db_session, seed.customer_a, 1, client=broken_neo4j)).recommendations) == 1


async def test_scores_are_descending(db_session, seed, broken_neo4j):
    out = await recommend(db_session, seed.customer_a, 10, client=broken_neo4j)
    scores = [Decimal(r.score) for r in out.recommendations]
    assert scores == sorted(scores, reverse=True)


# -- 理由 ---------------------------------------------------------------------------
async def test_reasons_reference_profile_fields_with_matching_values(db_session, seed, broken_neo4j):
    for cid in (seed.customer_a, seed.customer_b):
        profile = (await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == cid))).one()
        out = await recommend(db_session, cid, client=broken_neo4j)
        for r in out.recommendations:
            cited = [x for x in r.reasons if x.profile_field]
            assert cited, r.product_name  # 每款至少引用 1 项画像字段（FR-406）
            by_field = {x.profile_field: x for x in cited}
            level = by_field["risk_level_code"]
            assert level.value == profile.risk_level_code and profile.risk_level_code in level.text
            assert r.risk_level in level.text
            if "total_assets" in by_field:
                assert by_field["total_assets"].value == str(profile.total_assets)


# -- 风评过期、缺失（FR-209）---------------------------------------------------------
async def test_expired_assessment_returns_1005_and_no_recommendation(db_session, seed, broken_neo4j):
    yesterday = today_bj() - timedelta(days=1)
    await db_session.execute(
        update(FinCustomerProfile).where(FinCustomerProfile.customer_id == seed.customer_b).values(assessment_valid_until=yesterday)
    )
    with pytest.raises(BusinessError) as exc:
        await recommend(db_session, seed.customer_b, client=broken_neo4j)
    assert exc.value.code == BizCode.SUITABILITY_MISMATCH
    assert exc.value.data["reason_code"] == "ASSESSMENT_EXPIRED"


async def test_missing_risk_level_returns_1005(db_session, seed, broken_neo4j):
    await db_session.execute(
        update(FinCustomerProfile).where(FinCustomerProfile.customer_id == seed.customer_b).values(risk_level=None, risk_level_code=None, risk_score=None, assessment_valid_until=None)
    )
    with pytest.raises(BusinessError) as exc:
        await recommend(db_session, seed.customer_b, client=broken_neo4j)
    assert exc.value.data["reason_code"] == "ASSESSMENT_MISSING"


async def test_unknown_or_non_customer_is_404(db_session, seed, broken_neo4j):
    with pytest.raises(NotFoundError):
        await recommend(db_session, 999_999_999, client=broken_neo4j)
    with pytest.raises(NotFoundError):
        await recommend(db_session, seed.users["advisor_li"].id, client=broken_neo4j)


# -- 预警 ---------------------------------------------------------------------------
async def test_open_alert_adds_notice_and_penalises_risk(db_session, seed, broken_neo4j):
    base = await recommend(db_session, seed.customer_a, 10, client=broken_neo4j)
    assert base.risk_alert_notice is None
    db_session.add(
        FinRiskAlert(
            alert_no="T-ADV-0001",
            customer_id=seed.customer_a,
            alert_source="规则命中",
            alert_type="大额交易",
            alert_level="中",
            confidence=Decimal("0.65"),
            trigger_rules=["RW-002"],
            status="未处理",
        )
    )
    await db_session.flush()
    alerted = await recommend(db_session, seed.customer_a, 10, client=broken_neo4j)
    assert alerted.risk_alert_notice == "该客户存在未结案的风控预警（编号 T-ADV-0001，等级 中），推荐仅供参考。"
    before = {r.product_id: Decimal(r.score) for r in base.recommendations}
    after = {r.product_id: Decimal(r.score) for r in alerted.recommendations}
    r4 = [r.product_id for r in base.recommendations if r.risk_level == "R4"]
    assert r4 and all(after[i] < before[i] for i in r4)  # 高风险产品降权


async def test_closed_alert_does_not_trigger_notice(db_session, seed, broken_neo4j):
    db_session.add(
        FinRiskAlert(
            alert_no="T-ADV-0002",
            customer_id=seed.customer_a,
            alert_source="规则命中",
            alert_type="大额交易",
            alert_level="中",
            confidence=Decimal("0.65"),
            trigger_rules=["RW-002"],
            status="已排除",
            handler_id=seed.users["risk_qian"].id,
            handle_result="误报",
            handle_time=datetime.now(),  # 已排除要求处理人、结论、时间都填
        )
    )
    await db_session.flush()
    assert (await recommend(db_session, seed.customer_a, client=broken_neo4j)).risk_alert_notice is None


# -- 图谱降级 -----------------------------------------------------------------------
async def test_graph_unavailable_degrades_visibly_but_keeps_suitability(db_session, seed, broken_neo4j):
    out = await recommend(db_session, seed.customer_b, client=broken_neo4j)
    assert "neo4j" in out.degraded
    assert "图谱服务不可用" in out.reasoning  # 不静默：说明没有评估行业分散度
    assert {r.risk_level for r in out.recommendations} == {"R1"}  # 适当性不依赖图谱，仍然生效
    graph_calls = [c for c in out.tool_calls if c["tool"].startswith("graph_")]
    assert graph_calls and all(c["status"] == "error" for c in graph_calls)
    assert all(not any(x.profile_field is None and "行业" in x.text for x in r.reasons) for r in out.recommendations)


async def test_graph_available_adds_diversification_reasons(db_session, seed, graph_client):
    out = await recommend(db_session, seed.customer_a, 5)
    assert "neo4j" not in out.degraded
    texts = [x.text for r in out.recommendations for x in r.reasons if x.profile_field is None]
    assert any("持仓最集中" in t for t in texts)
