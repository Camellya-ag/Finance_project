"""产品种子（表设计第十节）：50 个理财产品，只写 fin_product。

用法（在 backend/ 下）：
    .venv/Scripts/python.exe scripts/seed_products.py

- 用应用账号 app_rw 连接（只需 SELECT / INSERT / UPDATE）。
- 幂等：按 product_code 比对后只写有变化的列，第二次运行不改任何行。不删除任何产品。
- 分布：8 个产品类型、R1–R5 都有、每个等级至少 5 个"在售"，另有"暂停""到期"各 2 个
  （测"非在售不放行"）；R5 在售至少 1 个（客户 A 买 R5 被拦截的演示，OQ-01）。
- 前 11 个产品名称与参数取自 input/公司业务/个人理财产品手册.md（QDII 归入股票基金，
  手册的产品代码是 XXXXXX，这里统一编为 F000001 起）。其余为合成数据。
- 金额、净值、收益率、费率都用 Decimal：收益率与费率存百分数值（4.5000 表示 4.5%），
  净值 6 位小数（表设计一）。
- 基金类（货币、债券、混合、股票）填 fund_manager，共 15 位基金经理，部分经理管理多只产品，
  供 D4 图谱的 MANAGED_BY 关系使用。
- 保险产品的 term_days 填建议持有期限（手册"适合期限 10年+"），不是保险期间。
"""

from __future__ import annotations

import asyncio
import sys
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.model.entities import FinProduct  # noqa: E402

PRODUCT_TYPES = ("货币基金", "债券基金", "混合基金", "股票基金", "银行理财", "保险产品", "信托产品", "结构性存款")
FUND_TYPES = frozenset({"货币基金", "债券基金", "混合基金", "股票基金"})
NAV_DATE = date(2026, 12, 3)

# 基金类费率（手册 6.1：申购 1 折后费率；赎回取 30–365 天档）
_FEES = {
    "货币基金": ("0", "0"),
    "债券基金": ("0.0800", "0.1000"),
    "混合基金": ("0.1500", "0.5000"),
    "股票基金": ("0.1500", "0.5000"),
}


def _p(
    seq: int,
    name: str,
    ptype: str,
    risk: str,
    ret: str,
    min_amount: str,
    term_days: int,
    nav: str,
    manager: str | None = None,
    *,
    status: str = "在售",
    nav_date: date = NAV_DATE,
    fees: tuple[str, str] | None = None,
) -> dict[str, Any]:
    buy, redeem = fees or _FEES.get(ptype, ("0", "0"))
    return {
        "product_code": f"F{seq:06d}",
        "product_name": name,
        "product_type": ptype,
        "risk_level": risk,
        "expected_return": Decimal(ret),
        "min_amount": Decimal(min_amount),
        "term_days": term_days,
        "fund_manager": manager,
        "nav": Decimal(nav),
        "nav_date": nav_date,
        "purchase_fee_rate": Decimal(buy),
        "redeem_fee_rate": Decimal(redeem),
        "status": status,
    }


_TRUST = ("1.0000", "0")

PRODUCTS: list[dict[str, Any]] = [
    # ---- 手册里的 11 个产品 ----
    _p(1, "XX货币市场基金", "货币基金", "R1", "2.0000", "1", 0, "1.000000", "王志远"),
    _p(2, "XX稳健增利债券A", "债券基金", "R2", "4.5000", "1000", 0, "1.358214", "李明哲"),
    _p(3, "XX平衡优选混合", "混合基金", "R3", "8.2000", "5000", 0, "2.315648", "张海峰"),
    _p(4, "XX科技创新股票", "股票基金", "R4", "15.6000", "10000", 0, "2.876543", "陈思睿"),
    _p(5, "XX全球精选QDII", "股票基金", "R4", "12.9000", "50000", 0, "1.386210", "刘振宇",
       fees=("0.1600", "0.5000")),
    _p(6, "XX红利价值股票", "股票基金", "R3", "6.9000", "5000", 0, "1.876532", "赵承德"),
    _p(7, "XX季季盈90天", "银行理财", "R2", "4.0000", "10000", 90, "1.009872"),
    _p(8, "XX年年盈365天", "银行理财", "R3", "4.8000", "50000", 365, "1.048213"),
    _p(9, "XX结构性存款（挂钩型）", "结构性存款", "R2", "4.2000", "200000", 91, "1.000000"),
    _p(10, "XX福享年金保险", "保险产品", "R2", "3.0000", "10000", 3650, "1.000000"),
    _p(11, "XX传世增额终身寿险", "保险产品", "R2", "3.0000", "10000", 3650, "1.000000"),
    # ---- R1 ----
    _p(12, "XX现金宝货币B", "货币基金", "R1", "1.9500", "1", 0, "1.000000", "王志远"),
    _p(13, "XX天天利货币A", "货币基金", "R1", "1.8800", "1", 0, "1.000000", "孙立新"),
    _p(14, "XX短债优选债券A", "债券基金", "R1", "2.6000", "100", 0, "1.052381", "李明哲"),
    _p(15, "XX同业存单指数7天持有", "债券基金", "R1", "2.3000", "10", 7, "1.021456", "周雅琴"),
    _p(16, "XX天天盈现金管理", "银行理财", "R1", "2.1000", "1", 0, "1.000000"),
    _p(17, "XX月月享30天", "银行理财", "R1", "2.4000", "1000", 30, "1.012345"),
    _p(18, "XX安心结构性存款（保本型）", "结构性存款", "R1", "2.2000", "50000", 91, "1.000000"),
    _p(19, "XX安享两全保险", "保险产品", "R1", "2.5000", "10000", 1825, "1.000000"),
    # ---- R2 ----
    _p(20, "XX稳健增利债券C", "债券基金", "R2", "4.3000", "1000", 0, "1.342107", "李明哲",
       fees=("0", "0.1000")),
    _p(21, "XX信用精选债券", "债券基金", "R2", "4.1000", "1000", 0, "1.186532", "周雅琴"),
    _p(22, "XX纯债增强债券", "债券基金", "R2", "4.6000", "1000", 0, "1.224318", "吴建平"),
    _p(23, "XX双债增利债券", "债券基金", "R2", "4.4000", "1000", 0, "1.153290", "吴建平"),
    _p(24, "XX半年盈180天", "银行理财", "R2", "3.8000", "10000", 180, "1.018765"),
    _p(25, "XX固收增强270天", "银行理财", "R2", "3.9000", "10000", 270, "1.026543"),
    _p(26, "XX黄金挂钩结构性存款", "结构性存款", "R2", "3.6000", "50000", 182, "1.000000"),
    _p(27, "XX季季盈90天（2026年第3期）", "银行理财", "R2", "3.9000", "10000", 90, "1.009650",
       status="到期", nav_date=date(2026, 9, 30)),
    # ---- R3 ----
    _p(28, "XX稳健配置混合", "混合基金", "R3", "6.0000", "1000", 0, "1.432179", "郑晓楠"),
    _p(29, "XX可转债精选债券", "债券基金", "R3", "6.5000", "1000", 0, "1.298765", "吴建平"),
    _p(30, "XX养老目标2040混合", "混合基金", "R3", "5.8000", "1000", 0, "1.152340", "何静怡"),
    _p(31, "XX沪深300指数", "股票基金", "R3", "7.0000", "10", 0, "1.623412", "冯国栋"),
    _p(32, "XX鑫享1年持有混合", "混合基金", "R3", "6.3000", "1000", 365, "1.087654", "张海峰"),
    _p(33, "XX盈稳固收集合信托", "信托产品", "R3", "6.2000", "1000000", 365, "1.000000", fees=_TRUST),
    _p(34, "XX权益增强理财18个月", "银行理财", "R3", "5.2000", "10000", 548, "1.031298"),
    _p(35, "XX投连稳健账户保险", "保险产品", "R3", "4.5000", "10000", 1825, "1.000000"),
    _p(36, "XX均衡成长混合", "混合基金", "R3", "7.5000", "1000", 0, "1.765430", "郑晓楠", status="暂停"),
    # ---- R4 ----
    _p(37, "XX消费升级股票", "股票基金", "R4", "11.0000", "1000", 0, "2.104536", "许文涛"),
    _p(38, "XX医药健康混合", "混合基金", "R4", "10.5000", "1000", 0, "1.954321", "高慧敏"),
    _p(39, "XX新能源产业股票", "股票基金", "R4", "13.2000", "1000", 0, "1.678902", "林子轩"),
    _p(40, "XX成长先锋混合", "混合基金", "R4", "10.0000", "1000", 0, "3.012345", "张海峰"),
    _p(41, "XX中证500指数增强", "股票基金", "R4", "9.5000", "10", 0, "1.456789", "冯国栋"),
    _p(42, "XX港股通精选股票", "股票基金", "R4", "12.0000", "1000", 0, "0.987654", "刘振宇"),
    _p(43, "XX城市更新集合信托", "信托产品", "R4", "7.5000", "1000000", 730, "1.000000", fees=_TRUST),
    _p(44, "XX纳斯达克100QDII", "股票基金", "R4", "14.0000", "10000", 0, "1.856732", "刘振宇",
       status="暂停", fees=("0.1600", "0.5000")),
    # ---- R5 ----
    _p(45, "XX半导体先锋股票", "股票基金", "R5", "18.0000", "10000", 0, "1.523401", "陈思睿"),
    _p(46, "XX创新药主题股票", "股票基金", "R5", "17.0000", "10000", 0, "1.204567", "高慧敏"),
    _p(47, "XX商品趋势混合", "混合基金", "R5", "14.0000", "10000", 0, "1.098765", "林子轩"),
    _p(48, "XX量化对冲精选集合信托", "信托产品", "R5", "12.0000", "1000000", 730, "1.000000", fees=_TRUST),
    _p(49, "XX股权投资集合信托", "信托产品", "R5", "15.0000", "1000000", 1825, "1.000000", fees=_TRUST),
    _p(50, "XX中证1000雪球结构化信托", "信托产品", "R5", "10.0000", "1000000", 365, "1.000000", fees=_TRUST,
       status="到期", nav_date=date(2026, 11, 30)),
]


def validate_products(products: list[dict[str, Any]] = PRODUCTS) -> None:
    """检查表设计第十节的分布要求，不满足时抛 ValueError。"""
    codes = [p["product_code"] for p in products]
    if len(products) != 50 or len(set(codes)) != 50:
        raise ValueError("产品必须是 50 个且 product_code 不重复")
    if set(p["product_type"] for p in products) != set(PRODUCT_TYPES):
        raise ValueError("8 个产品类型都要有")
    on_sale = Counter(p["risk_level"] for p in products if p["status"] == "在售")
    if any(on_sale[r] < 5 for r in ("R1", "R2", "R3", "R4", "R5")):
        raise ValueError(f"每个等级至少 5 个在售: {dict(on_sale)}")
    status = Counter(p["status"] for p in products)
    if status["暂停"] != 2 or status["到期"] != 2:
        raise ValueError(f"暂停、到期各 2 个: {dict(status)}")
    for p in products:
        if (p["product_type"] in FUND_TYPES) != (p["fund_manager"] is not None):
            raise ValueError(f"{p['product_code']}: 基金类必须且只有基金类填基金经理")
        if p["nav"] <= 0 or p["min_amount"] < 0 or p["term_days"] < 0:
            raise ValueError(f"{p['product_code']}: 数值不合法")


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return a is not None and b is not None and Decimal(a) == Decimal(b)
    return a == b


async def seed_products(session: AsyncSession) -> dict[str, int]:
    """按 product_code upsert，返回 {inserted, updated, unchanged}。不提交，由调用方控制事务。"""
    validate_products()
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    existing = {
        p.product_code: p
        for p in (
            await session.scalars(
                select(FinProduct).where(FinProduct.product_code.in_([x["product_code"] for x in PRODUCTS]))
            )
        ).all()
    }
    for values in PRODUCTS:
        row = existing.get(values["product_code"])
        if row is None:
            session.add(FinProduct(**values))
            counts["inserted"] += 1
            continue
        dirty = False
        for col, val in values.items():
            if not _same(getattr(row, col), val):
                setattr(row, col, val)
                dirty = True
        counts["updated" if dirty else "unchanged"] += 1
    await session.flush()
    return counts


async def main() -> int:
    from app.core.database import close_redis, dispose_engines, get_sessionmaker

    try:
        async with get_sessionmaker()() as session:
            async with session.begin():
                counts = await seed_products(session)
        print(f"fin_product  新增 {counts['inserted']:3d}  更新 {counts['updated']:3d}  未变 {counts['unchanged']:3d}")
        changed = counts["inserted"] or counts["updated"]
        print("产品种子有变化，已提交。" if changed else "产品种子与库中一致，没有任何改动。")
        return 0
    finally:
        await dispose_engines()
        await close_redis()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
