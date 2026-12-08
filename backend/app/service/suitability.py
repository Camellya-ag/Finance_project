"""适当性检查（架构 4.1，FR-205、FR-208、FR-209）：系统里唯一的适当性判定点。

    SuitabilityService.check(customer_id, product_id, db) -> SuitabilityResult

推荐流水线的过滤（filter_suitable）和下单前校验（ensure_suitable）都调用 check，
代码里不允许出现第二份等级比较。

判定顺序（熔断优先于矩阵，任何一步不过都不返回 is_suitable=true）：
1. 产品不存在 → 404；矩阵配置缺失或读取失败 → 500；产品不是"在售" → PRODUCT_NOT_ON_SALE。
   客户不存在（或不是客户账号）→ 404。
2. 没有画像，或画像的正式等级 risk_level_code 为空 → ASSESSMENT_MISSING（FR-808）。
   有等级但没有风评有效期，同样按"没有有效风评"处理。
3. assessment_valid_until < 今天 → ASSESSMENT_EXPIRED（昨天到期算过期，今天到期仍有效，FR-209）。
4. 按 sys_user.birth_date 算周岁，< 18 或 > 80 → MANUAL_REVIEW（18 岁、80 岁正常）。
   出生日期为空时无法确认年龄，同样 MANUAL_REVIEW（失败即关闭）。
5. 允许的最高等级 = 矩阵对客户等级的上限；若无收入（annual_income = 0）且总资产 < 1 万，
   再压到 R2。收入或资产为空时按 0 处理（失败即关闭）。
6. 产品等级 ≤ 允许上限则通过；否则 LEVEL_EXCEEDED，若只因第 5 步的压低才不通过则 INCOME_ASSET_LIMIT。

约定：
- 等级比较一律用 risk_rank，不比较字符串（OQ-11）。
- 只读画像上的正式等级，不在这里重算研判（架构 4.1）。
- 不使用图谱的 SUITABLE_FOR 关系，它只用于展示（需求 §3.2）。
- 赎回不调用本模块：赎回只核验持仓与权限（FR-209）。
- 时间按北京时间（表设计一"时区"）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import BACKEND_ROOT, get_settings
from app.core.exceptions import AppError, BizCode, BusinessError, NotFoundError
from app.model.entities import FinCustomerProfile, FinProduct, SysUser
from app.model.enums import CUSTOMER_RISK_CODES, PRODUCT_RISK_CODES, risk_rank

logger = logging.getLogger("app.suitability")

CONFIG_DIR = BACKEND_ROOT / "app" / "config_data"
_BJ = timezone(timedelta(hours=8))


# ---------------------------------------------------------------- 原因码（API 1.3）
class ReasonCode:
    LEVEL_EXCEEDED = "LEVEL_EXCEEDED"
    ASSESSMENT_EXPIRED = "ASSESSMENT_EXPIRED"
    ASSESSMENT_MISSING = "ASSESSMENT_MISSING"
    MANUAL_REVIEW = "MANUAL_REVIEW"
    INCOME_ASSET_LIMIT = "INCOME_ASSET_LIMIT"
    PRODUCT_NOT_ON_SALE = "PRODUCT_NOT_ON_SALE"


REASON_MESSAGES: dict[str, str] = {
    ReasonCode.LEVEL_EXCEEDED: "产品风险等级高于客户可购买的最高等级",
    ReasonCode.ASSESSMENT_EXPIRED: "风险测评已过期，请重新测评",
    ReasonCode.ASSESSMENT_MISSING: "请先完成风险测评",
    ReasonCode.MANUAL_REVIEW: "客户年龄不在 18–80 周岁之间，需人工审核",
    ReasonCode.INCOME_ASSET_LIMIT: "无收入且资产不足 1 万元，只能购买 R1–R2 产品",
    ReasonCode.PRODUCT_NOT_ON_SALE: "产品当前不在售",
}


class SuitabilityConfigError(AppError):
    """矩阵配置缺失或不完整：暂停办理，返回 500（API 1.3），绝不放行。"""

    http_status = 500
    code = 500
    default_message = "适当性规则未加载，暂停办理"


# ---------------------------------------------------------------- 结果
class RiskLevelMatch(BaseModel):
    customer_level: str | None
    max_allowed: str | None
    product_level: str


class SuitabilityResult(BaseModel):
    is_suitable: bool
    risk_level_match: RiskLevelMatch
    need_disclosure: bool
    reason_code: str | None
    rule_version: str


# ---------------------------------------------------------------- 矩阵配置
@dataclass(frozen=True)
class SuitabilityMatrix:
    version: str
    max_product_level: dict[str, str]  # C1–C5 → R1–R5
    age_min: int
    age_max: int
    no_income_asset_below: Decimal
    no_income_cap: str
    need_disclosure: bool
    sellable_status: frozenset[str]


def _require(cfg: Any, *keys: str) -> Any:
    node = cfg
    for k in keys:
        if not isinstance(node, dict) or k not in node:
            raise SuitabilityConfigError(f"适当性矩阵缺少配置项 {'.'.join(keys)}")
        node = node[k]
    return node


def parse_matrix(cfg: Any) -> SuitabilityMatrix:
    """校验并解析 suitability.yaml 的内容。任何缺键、取值不合法都抛 SuitabilityConfigError。"""
    version = _require(cfg, "version")
    if not isinstance(version, str) or not version.strip():
        raise SuitabilityConfigError("适当性矩阵 version 为空")

    levels = _require(cfg, "max_product_level")
    if not isinstance(levels, dict) or set(levels) != set(CUSTOMER_RISK_CODES):
        raise SuitabilityConfigError("适当性矩阵 max_product_level 必须且只能覆盖 C1–C5")
    if any(v not in PRODUCT_RISK_CODES for v in levels.values()):
        raise SuitabilityConfigError("适当性矩阵 max_product_level 的上限必须是 R1–R5")

    age_min = _require(cfg, "circuit_breakers", "age", "min")
    age_max = _require(cfg, "circuit_breakers", "age", "max")
    if type(age_min) is not int or type(age_max) is not int or not 0 <= age_min <= age_max:
        raise SuitabilityConfigError("适当性矩阵年龄熔断配置不合法")

    try:
        asset_below = Decimal(str(_require(cfg, "circuit_breakers", "no_income_low_asset", "asset_below")))
    except InvalidOperation as exc:
        raise SuitabilityConfigError("适当性矩阵 asset_below 不是数值") from exc
    if not asset_below.is_finite() or asset_below < 0:
        raise SuitabilityConfigError("适当性矩阵 asset_below 不合法")
    cap = _require(cfg, "circuit_breakers", "no_income_low_asset", "cap")
    if cap not in PRODUCT_RISK_CODES:
        raise SuitabilityConfigError("适当性矩阵 no_income_low_asset.cap 必须是 R1–R5")

    need_disclosure = _require(cfg, "need_disclosure")
    if not isinstance(need_disclosure, bool):
        raise SuitabilityConfigError("适当性矩阵 need_disclosure 必须是布尔值")

    sellable = _require(cfg, "sellable_status")
    if not isinstance(sellable, list) or not sellable or not all(isinstance(s, str) and s for s in sellable):
        raise SuitabilityConfigError("适当性矩阵 sellable_status 不能为空")

    return SuitabilityMatrix(
        version=version.strip(),
        max_product_level={str(k): str(v) for k, v in levels.items()},
        age_min=age_min,
        age_max=age_max,
        no_income_asset_below=asset_below,
        no_income_cap=cap,
        need_disclosure=need_disclosure,
        sellable_status=frozenset(sellable),
    )


def matrix_path() -> Path:
    return CONFIG_DIR / get_settings().SUITABILITY_MATRIX_FILE


_matrix_cache: SuitabilityMatrix | None = None


def load_matrix(path: Path | None = None) -> SuitabilityMatrix:
    """读文件并解析。读取或解析失败统一抛 SuitabilityConfigError。"""
    path = path or matrix_path()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SuitabilityConfigError(f"适当性矩阵读取失败：{type(exc).__name__}") from exc
    return parse_matrix(raw)


def get_matrix() -> SuitabilityMatrix:
    """取矩阵。成功的结果缓存（改矩阵需重启）；失败不缓存，下次 check 再读，修好文件即可恢复。

    启动时不读也不崩：配置有问题只会让每次 check 返回 500，不影响其他接口。
    """
    global _matrix_cache
    if _matrix_cache is None:
        try:
            _matrix_cache = load_matrix()
        except SuitabilityConfigError as exc:
            logger.error("适当性矩阵不可用，适当性检查一律暂停: %s", exc.message)
            raise
    return _matrix_cache


def reset_matrix_cache() -> None:
    global _matrix_cache
    _matrix_cache = None


# ---------------------------------------------------------------- 辅助
def today_bj() -> date:
    return datetime.now(_BJ).date()


def age_on(birth: date, today: date) -> int:
    """周岁：今天过了生日才加一岁。2 月 29 日出生的人，平年在 3 月 1 日满岁。"""
    return today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))


def _cap(a: str, b: str) -> str:
    return a if risk_rank(a) <= risk_rank(b) else b


# ---------------------------------------------------------------- 服务
class SuitabilityService:
    """适当性的唯一判定点。所有方法只读，不写库。"""

    @staticmethod
    async def check(customer_id: int, product_id: int, db: AsyncSession) -> SuitabilityResult:
        """判定某客户能否购买某产品。不通过时返回 is_suitable=false 的结果并写日志，不抛异常。

        抛出：NotFoundError（产品或客户不存在，404）、SuitabilityConfigError（矩阵缺失，500）。
        赎回不调用本函数（FR-209）。
        """
        product = await db.get(FinProduct, product_id)
        if product is None:
            raise NotFoundError("产品不存在")
        matrix = get_matrix()

        user = await db.get(SysUser, customer_id)
        if user is None or user.user_type != "CUSTOMER":
            raise NotFoundError("客户不存在")
        profile = (
            await db.execute(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id))
        ).scalar_one_or_none()
        customer_level = profile.risk_level_code if profile is not None else None

        def result(reason: str | None, max_allowed: str | None = None) -> SuitabilityResult:
            r = SuitabilityResult(
                is_suitable=reason is None,
                risk_level_match=RiskLevelMatch(
                    customer_level=customer_level, max_allowed=max_allowed, product_level=product.risk_level
                ),
                need_disclosure=matrix.need_disclosure,
                reason_code=reason,
                rule_version=matrix.version,
            )
            if reason is not None:
                # 只记编号和原因，不记姓名、证件号等（架构 4.10）
                logger.info(
                    "适当性不通过 customer_id=%s product_id=%s reason=%s rule_version=%s",
                    customer_id, product_id, reason, matrix.version,
                )
            return r

        # 1. 产品状态
        if product.status not in matrix.sellable_status:
            return result(ReasonCode.PRODUCT_NOT_ON_SALE)

        # 2. 风评缺失
        if profile is None or not customer_level or profile.assessment_valid_until is None:
            return result(ReasonCode.ASSESSMENT_MISSING)

        # 3. 风评过期
        today = today_bj()
        if profile.assessment_valid_until < today:
            return result(ReasonCode.ASSESSMENT_EXPIRED)

        # 4. 年龄熔断
        if user.birth_date is None:
            return result(ReasonCode.MANUAL_REVIEW)
        age = age_on(user.birth_date, today)
        if age < matrix.age_min or age > matrix.age_max:
            return result(ReasonCode.MANUAL_REVIEW)

        # 5. 允许的最高等级
        matrix_max = matrix.max_product_level[customer_level]
        allowed = matrix_max
        income = profile.annual_income if profile.annual_income is not None else Decimal(0)
        assets = profile.total_assets if profile.total_assets is not None else Decimal(0)
        if income == 0 and assets < matrix.no_income_asset_below:
            allowed = _cap(matrix_max, matrix.no_income_cap)

        # 6. 比较等级
        product_rank = risk_rank(product.risk_level)
        if product_rank <= risk_rank(allowed):
            return result(None, allowed)
        if product_rank <= risk_rank(matrix_max):
            return result(ReasonCode.INCOME_ASSET_LIMIT, allowed)
        return result(ReasonCode.LEVEL_EXCEEDED, allowed)

    @classmethod
    async def filter_suitable(cls, customer_id: int, product_ids: list[int], db: AsyncSession) -> list[int]:
        """推荐流水线用：先过滤后排序（FR-405）。返回通过的产品编号，保持入参顺序、去重。

        产品不存在时视为不通过（不放行）；矩阵缺失、客户不存在照常抛出。
        """
        passed: list[int] = []
        seen: set[int] = set()
        for pid in product_ids:
            if pid in seen:
                continue
            seen.add(pid)
            try:
                res = await cls.check(customer_id, pid, db)
            except NotFoundError:
                if await db.get(FinProduct, pid) is None:
                    continue
                raise
            if res.is_suitable:
                passed.append(pid)
        return passed

    @classmethod
    async def ensure_suitable(cls, customer_id: int, product_id: int, db: AsyncSession) -> SuitabilityResult:
        """下单与适当性接口用：通过时返回结果，不通过时抛业务异常 1005，data 为完整结果。"""
        res = await cls.check(customer_id, product_id, db)
        if not res.is_suitable:
            raise BusinessError(
                BizCode.SUITABILITY_MISMATCH,
                REASON_MESSAGES.get(res.reason_code or "", "适当性不匹配"),
                data=res.model_dump(),
            )
        return res

    @classmethod
    async def effective_max_level(cls, customer_id: int, db: AsyncSession) -> dict[str, Any]:
        """客户当前实际可买的最高产品风险等级（OQ-55：资格判断题共用矩阵口径，不复制规则）。

        返回 {"max_level": str|None, "reason": str|None, "customer_level": str|None}：
        - max_level 为 None 表示当前买不了任何产品，reason 说明原因（风评缺失/过期/年龄熔断）；
        - reason 为 INCOME_ASSET_LIMIT 时 max_level 已被收入资产条款压低。
        与 check 的第 2~5 步同一份矩阵逻辑，只是不针对具体产品。
        """
        matrix = get_matrix()
        user = await db.get(SysUser, customer_id)
        if user is None or user.user_type != "CUSTOMER":
            raise NotFoundError("客户不存在")
        profile = (
            await db.execute(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id))
        ).scalar_one_or_none()
        customer_level = profile.risk_level_code if profile is not None else None
        base = {"max_level": None, "customer_level": customer_level}

        if profile is None or not customer_level or profile.assessment_valid_until is None:
            return {**base, "reason": ReasonCode.ASSESSMENT_MISSING}
        today = today_bj()
        if profile.assessment_valid_until < today:
            return {**base, "reason": ReasonCode.ASSESSMENT_EXPIRED}
        if user.birth_date is None:
            return {**base, "reason": ReasonCode.MANUAL_REVIEW}
        age = age_on(user.birth_date, today)
        if age < matrix.age_min or age > matrix.age_max:
            return {**base, "reason": ReasonCode.MANUAL_REVIEW}

        matrix_max = matrix.max_product_level[customer_level]
        allowed = matrix_max
        income = profile.annual_income if profile.annual_income is not None else Decimal(0)
        assets = profile.total_assets if profile.total_assets is not None else Decimal(0)
        capped = income == 0 and assets < matrix.no_income_asset_below
        if capped:
            allowed = _cap(matrix_max, matrix.no_income_cap)
        return {
            "max_level": allowed,
            "reason": ReasonCode.INCOME_ASSET_LIMIT if capped else None,
            "customer_level": customer_level,
            "matrix_max": matrix_max,
        }
