"""SuitabilityService.check 的判定顺序与边界（架构 4.1，FR-205、FR-208、FR-209，需求 5.11）。"""

from __future__ import annotations

import logging
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from app.core.exceptions import BizCode, BusinessError, NotFoundError
from app.service import suitability as suit_mod
from app.service.suitability import (
    ReasonCode,
    SuitabilityConfigError,
    SuitabilityService,
    age_on,
    parse_matrix,
    today_bj,
)
from tests.suitability.conftest import years_ago

pytestmark = pytest.mark.db

check = SuitabilityService.check
YAML_CFG = yaml.safe_load(suit_mod.matrix_path().read_text(encoding="utf-8"))
YAML_VERSION = YAML_CFG["version"]


# ---------------------------------------------------------------- 5.11 的 9 个矩阵边界用例
@pytest.mark.parametrize(
    ("level", "product", "ok"),
    [
        ("C1", "R1", True), ("C1", "R2", False),
        ("C2", "R2", True), ("C2", "R3", False),
        ("C3", "R3", True), ("C3", "R4", False),
        ("C4", "R4", True), ("C4", "R5", False),
        ("C5", "R5", True),
    ],
)
async def test_matrix_boundaries(factory, db_session, level, product, ok):
    c = await factory.customer(level)
    p = await factory.product(product)
    r = await check(c.id, p.id, db_session)
    assert r.is_suitable is ok
    assert r.reason_code == (None if ok else ReasonCode.LEVEL_EXCEEDED)
    assert r.risk_level_match.customer_level == level
    assert r.risk_level_match.max_allowed == "R" + level[1]
    assert r.risk_level_match.product_level == product
    assert r.rule_version == YAML_VERSION == "v1-requirement"
    assert r.need_disclosure is False


async def test_c1_red_line_only_r1(factory, db_session):
    """C1 只能买 R1：R2–R5 全部不通过（两套口径下 C1 都不能买 R3 及以上）。"""
    c = await factory.customer("C1")
    results = {}
    for risk in ("R1", "R2", "R3", "R4", "R5"):
        p = await factory.product(risk)
        results[risk] = await check(c.id, p.id, db_session)
    assert results["R1"].is_suitable is True
    for risk in ("R2", "R3", "R4", "R5"):
        assert results[risk].is_suitable is False
        assert results[risk].reason_code == ReasonCode.LEVEL_EXCEEDED


async def test_every_level_pair_matches_rank_rule(factory, db_session):
    """25 种组合全部符合"产品档位 ≤ 客户档位"。"""
    products = {r: await factory.product(r) for r in ("R1", "R2", "R3", "R4", "R5")}
    for lv in range(1, 6):
        c = await factory.customer(f"C{lv}")
        for pr in range(1, 6):
            r = await check(c.id, products[f"R{pr}"].id, db_session)
            assert r.is_suitable is (pr <= lv), (lv, pr)


# ---------------------------------------------------------------- 年龄熔断
def test_age_on_counts_full_years():
    from datetime import date

    assert age_on(date(2008, 12, 5), date(2026, 12, 4)) == 17
    assert age_on(date(2008, 12, 4), date(2026, 12, 4)) == 18
    assert age_on(date(2004, 2, 29), date(2026, 2, 28)) == 21
    assert age_on(date(2004, 2, 29), date(2026, 3, 1)) == 22


@pytest.mark.parametrize(
    ("birth_kw", "age", "ok"),
    [
        ({"n": 18, "days": 1}, 17, False),  # 明天满 18：今天 17 岁
        ({"n": 18}, 18, True),  # 今天满 18
        ({"n": 81, "days": 1}, 80, True),  # 明天满 81：今天 80 岁
        ({"n": 81}, 81, False),  # 今天满 81
    ],
)
async def test_age_circuit_breaker(factory, db_session, birth_kw, age, ok):
    birth = years_ago(birth_kw["n"], days=birth_kw.get("days", 0))
    assert age_on(birth, today_bj()) == age
    c = await factory.customer("C5", birth=birth)
    p = await factory.product("R1")
    r = await check(c.id, p.id, db_session)
    assert r.is_suitable is ok
    assert r.reason_code == (None if ok else ReasonCode.MANUAL_REVIEW)
    if not ok:
        assert r.risk_level_match.max_allowed is None


async def test_unknown_birth_date_needs_manual_review(factory, db_session):
    c = await factory.customer("C3", birth=None)
    p = await factory.product("R1")
    r = await check(c.id, p.id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.MANUAL_REVIEW)


# ---------------------------------------------------------------- 无收入且资产 < 1 万
async def test_no_income_9999_capped_at_r2(factory, db_session):
    c = await factory.customer("C4", income=Decimal("0"), assets=Decimal("9999"))
    r2 = await check(c.id, (await factory.product("R2")).id, db_session)
    r3 = await check(c.id, (await factory.product("R3")).id, db_session)
    r4 = await check(c.id, (await factory.product("R4")).id, db_session)
    r5 = await check(c.id, (await factory.product("R5")).id, db_session)
    assert r2.is_suitable is True and r2.risk_level_match.max_allowed == "R2"
    # 矩阵允许、只因熔断压低而不通过
    assert (r3.is_suitable, r3.reason_code) == (False, ReasonCode.INCOME_ASSET_LIMIT)
    assert (r4.is_suitable, r4.reason_code) == (False, ReasonCode.INCOME_ASSET_LIMIT)
    assert r4.risk_level_match.max_allowed == "R2"
    # 矩阵本身就不允许：报等级超限
    assert (r5.is_suitable, r5.reason_code) == (False, ReasonCode.LEVEL_EXCEEDED)


async def test_no_income_9999_99_still_capped(factory, db_session):
    c = await factory.customer("C3", income=Decimal("0"), assets=Decimal("9999.99"))
    r = await check(c.id, (await factory.product("R3")).id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.INCOME_ASSET_LIMIT)


async def test_no_income_10000_not_capped(factory, db_session):
    c = await factory.customer("C4", income=Decimal("0"), assets=Decimal("10000"))
    r = await check(c.id, (await factory.product("R4")).id, db_session)
    assert r.is_suitable is True and r.risk_level_match.max_allowed == "R4"


async def test_with_income_9999_not_capped(factory, db_session):
    c = await factory.customer("C4", income=Decimal("0.01"), assets=Decimal("9999"))
    r = await check(c.id, (await factory.product("R4")).id, db_session)
    assert r.is_suitable is True and r.risk_level_match.max_allowed == "R4"


async def test_cap_never_raises_low_level(factory, db_session):
    """C1 无收入低资产：上限仍是 R1，不会被"压到 R2"抬高。"""
    c = await factory.customer("C1", income=Decimal("0"), assets=Decimal("0"))
    r = await check(c.id, (await factory.product("R2")).id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.LEVEL_EXCEEDED)
    assert r.risk_level_match.max_allowed == "R1"


async def test_missing_income_or_assets_fail_closed(factory, db_session):
    """收入、资产为空按 0 处理：受 R2 上限约束。"""
    c = await factory.customer("C4", income=None, assets=None)
    r = await check(c.id, (await factory.product("R3")).id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.INCOME_ASSET_LIMIT)
    c2 = await factory.customer("C4", income=None, assets=Decimal("10000"))
    assert (await check(c2.id, (await factory.product("R4")).id, db_session)).is_suitable is True


# ---------------------------------------------------------------- 风评有效期与缺失
async def test_assessment_expired_yesterday(factory, db_session):
    c = await factory.customer("C5", valid_until=today_bj() - timedelta(days=1))
    r = await check(c.id, (await factory.product("R1")).id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.ASSESSMENT_EXPIRED)
    assert r.risk_level_match.customer_level == "C5" and r.risk_level_match.max_allowed is None


async def test_assessment_valid_until_today(factory, db_session):
    c = await factory.customer("C3", valid_until=today_bj())
    r = await check(c.id, (await factory.product("R3")).id, db_session)
    assert r.is_suitable is True


async def test_no_profile(factory, db_session):
    c = await factory.customer(profile=False)
    r = await check(c.id, (await factory.product("R1")).id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.ASSESSMENT_MISSING)
    assert r.risk_level_match.customer_level is None


async def test_profile_without_level(factory, db_session):
    c = await factory.customer(None)
    r = await check(c.id, (await factory.product("R1")).id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.ASSESSMENT_MISSING)


async def test_level_without_valid_until_is_missing(factory, db_session):
    c = await factory.customer("C3", valid_until=None)
    r = await check(c.id, (await factory.product("R1")).id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.ASSESSMENT_MISSING)


# ---------------------------------------------------------------- 判定顺序
async def test_order_not_on_sale_before_missing_assessment(factory, db_session):
    c = await factory.customer(profile=False)
    p = await factory.product("R1", status="暂停")
    assert (await check(c.id, p.id, db_session)).reason_code == ReasonCode.PRODUCT_NOT_ON_SALE


async def test_order_expired_before_age(factory, db_session):
    c = await factory.customer("C3", birth=years_ago(17), valid_until=today_bj() - timedelta(days=1))
    p = await factory.product("R1")
    assert (await check(c.id, p.id, db_session)).reason_code == ReasonCode.ASSESSMENT_EXPIRED


async def test_order_age_before_income(factory, db_session):
    c = await factory.customer("C3", birth=years_ago(81), income=Decimal("0"), assets=Decimal("0"))
    p = await factory.product("R3")
    assert (await check(c.id, p.id, db_session)).reason_code == ReasonCode.MANUAL_REVIEW


# ---------------------------------------------------------------- 产品
async def test_product_not_found(factory, db_session):
    c = await factory.customer("C5")
    with pytest.raises(NotFoundError):
        await check(c.id, 2**62, db_session)


@pytest.mark.parametrize("status", ["暂停", "到期", "清盘"])
async def test_product_not_on_sale(factory, db_session, status):
    c = await factory.customer("C5")
    p = await factory.product("R1", status=status)
    r = await check(c.id, p.id, db_session)
    assert (r.is_suitable, r.reason_code) == (False, ReasonCode.PRODUCT_NOT_ON_SALE)
    assert r.risk_level_match.product_level == "R1"


async def test_customer_not_found_or_employee(factory, db_session, world):
    p = await factory.product("R1")
    with pytest.raises(NotFoundError):
        await check(2**62, p.id, db_session)
    with pytest.raises(NotFoundError):
        await check(world.users["advisor1"].id, p.id, db_session)


# ---------------------------------------------------------------- 矩阵缺失或不完整
@pytest.fixture
def broken_matrix(monkeypatch):
    """把矩阵文件指向临时目录下的文件；返回写文件的函数。

    不用 pytest 的 tmp_path：本机 pytest-of-<用户> 目录可能被其他会话占用，与根 conftest 一样用 tempfile。
    """
    with tempfile.TemporaryDirectory(prefix="wealth-suit-") as d:
        target = Path(d) / "suitability.yaml"
        monkeypatch.setattr(suit_mod, "matrix_path", lambda: target)

        def write(content: str | None):
            if content is None:
                target.unlink(missing_ok=True)
            else:
                target.write_text(content, encoding="utf-8")
            suit_mod.reset_matrix_cache()

        yield write


def _yaml_without(*path: str) -> str:
    import copy

    cfg = copy.deepcopy(YAML_CFG)
    node = cfg
    for k in path[:-1]:
        node = node[k]
    del node[path[-1]]
    return yaml.safe_dump(cfg, allow_unicode=True)


@pytest.mark.parametrize(
    "content",
    [
        None,  # 文件不存在
        "version: [unclosed",  # YAML 语法错
        "",  # 空文件
        _yaml_without("version"),
        _yaml_without("max_product_level"),
        _yaml_without("max_product_level", "C3"),
        _yaml_without("circuit_breakers", "age"),
        _yaml_without("circuit_breakers", "no_income_low_asset", "cap"),
        _yaml_without("need_disclosure"),
        _yaml_without("sellable_status"),
    ],
    ids=["missing-file", "bad-yaml", "empty", "no-version", "no-matrix", "no-C3", "no-age", "no-cap",
         "no-disclosure", "no-sellable"],
)
async def test_matrix_missing_never_passes(factory, db_session, broken_matrix, content):
    c = await factory.customer("C5")
    p = await factory.product("R1")  # 最低风险产品也不放行
    broken_matrix(content)
    with pytest.raises(SuitabilityConfigError) as ei:
        await check(c.id, p.id, db_session)
    assert ei.value.http_status == 500 and ei.value.code == 500
    with pytest.raises(SuitabilityConfigError):
        await SuitabilityService.filter_suitable(c.id, [p.id], db_session)
    with pytest.raises(SuitabilityConfigError):
        await SuitabilityService.ensure_suitable(c.id, p.id, db_session)


async def test_matrix_recovers_after_file_fixed(factory, db_session, broken_matrix):
    c = await factory.customer("C3")
    p = await factory.product("R3")
    broken_matrix(None)
    with pytest.raises(SuitabilityConfigError):
        await check(c.id, p.id, db_session)
    broken_matrix(yaml.safe_dump(YAML_CFG, allow_unicode=True))
    assert (await check(c.id, p.id, db_session)).is_suitable is True


def _breakers(age_min, age_max, asset_below, cap) -> dict:
    return {"circuit_breakers": {"age": {"min": age_min, "max": age_max},
                                 "no_income_low_asset": {"asset_below": asset_below, "cap": cap}}}


@pytest.mark.parametrize(
    "patch",
    [
        {"max_product_level": {"C1": "R1", "C2": "R2", "C3": "R9", "C4": "R4", "C5": "R5"}},
        {"max_product_level": {"C1": "R1", "C2": "R2", "C3": "R3", "C4": "R4", "C5": "R5", "C6": "R5"}},
        _breakers("18", 80, "10000", "R2"),
        _breakers(18, 80, "abc", "R2"),
        _breakers(18, 80, "10000", "C2"),
        _breakers(81, 80, "10000", "R2"),
        _breakers(18, 80, "-1", "R2"),
        {"need_disclosure": "false"},
        {"sellable_status": []},
        {"version": "  "},
    ],
)
def test_parse_matrix_rejects_bad_values(patch):
    cfg = {**YAML_CFG, **patch}
    with pytest.raises(SuitabilityConfigError):
        parse_matrix(cfg)


def test_parse_matrix_reads_shipped_yaml():
    m = parse_matrix(YAML_CFG)
    assert m.version == YAML_VERSION
    assert m.max_product_level == {"C1": "R1", "C2": "R2", "C3": "R3", "C4": "R4", "C5": "R5"}
    assert (m.age_min, m.age_max, m.no_income_asset_below, m.no_income_cap) == (18, 80, Decimal("10000"), "R2")
    assert m.need_disclosure is False and m.sellable_status == {"在售"}


# ---------------------------------------------------------------- 日志
async def test_failure_logged_without_sensitive_fields(factory, db_session, caplog):
    c = await factory.customer("C1", id_card="110105199001011234")
    p = await factory.product("R2")
    with caplog.at_level(logging.INFO, logger="app.suitability"):
        await check(c.id, p.id, db_session)
    msgs = [r.getMessage() for r in caplog.records if r.name == "app.suitability"]
    assert len(msgs) == 1
    assert f"customer_id={c.id}" in msgs[0] and f"product_id={p.id}" in msgs[0]
    assert "LEVEL_EXCEEDED" in msgs[0]
    assert "110105199001011234" not in msgs[0] and "适当性测试客户" not in msgs[0]


async def test_pass_not_logged(factory, db_session, caplog):
    c = await factory.customer("C3")
    p = await factory.product("R1")
    with caplog.at_level(logging.INFO, logger="app.suitability"):
        await check(c.id, p.id, db_session)
    assert [r for r in caplog.records if r.name == "app.suitability"] == []


# ---------------------------------------------------------------- filter_suitable 与 ensure_suitable
async def test_filter_and_ensure_agree_with_check(factory, db_session):
    products = [await factory.product(r) for r in ("R1", "R2", "R3", "R4", "R5")]
    products.append(await factory.product("R1", status="到期"))
    ids = [p.id for p in products]
    customers = [
        await factory.customer("C1"),
        await factory.customer("C3"),
        await factory.customer("C5"),
        await factory.customer("C4", income=Decimal("0"), assets=Decimal("9999")),
        await factory.customer("C5", valid_until=today_bj() - timedelta(days=1)),
        await factory.customer("C5", birth=years_ago(17)),
        await factory.customer(profile=False),
    ]
    for c in customers:
        expected = [pid for pid in ids if (await check(c.id, pid, db_session)).is_suitable]
        assert await SuitabilityService.filter_suitable(c.id, ids, db_session) == expected
        for pid in ids:
            res = await check(c.id, pid, db_session)
            if res.is_suitable:
                assert await SuitabilityService.ensure_suitable(c.id, pid, db_session) == res
            else:
                with pytest.raises(BusinessError) as ei:
                    await SuitabilityService.ensure_suitable(c.id, pid, db_session)
                assert ei.value.code == BizCode.SUITABILITY_MISMATCH == 1005
                assert ei.value.http_status == 200
                assert ei.value.data == res.model_dump()


async def test_filter_keeps_order_dedups_and_skips_missing_product(factory, db_session):
    c = await factory.customer("C3")
    r3 = await factory.product("R3")
    r1 = await factory.product("R1")
    r4 = await factory.product("R4")
    got = await SuitabilityService.filter_suitable(c.id, [r3.id, 2**62, r1.id, r4.id, r3.id], db_session)
    assert got == [r3.id, r1.id]


async def test_filter_unknown_customer_raises(factory, db_session):
    p = await factory.product("R1")
    with pytest.raises(NotFoundError):
        await SuitabilityService.filter_suitable(2**62, [p.id], db_session)
