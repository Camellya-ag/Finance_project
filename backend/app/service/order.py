"""下单服务 OrderService：申购、赎回、转账、联系信息更新的受理，二次确认与幂等（架构 4.4，FR-503 至 FR-506）。

REST 接口（app/api/operation/）和业务操作 Agent 调用同一组方法，二次确认状态只在这里。

对外接口
--------
    svc = OrderService(db, via_agent=None)        # 经对话进入时 via_agent 传 Agent 名，授权会再核 Agent 能力上限

    await svc.submit(principal, op, idempotency_key=..., session_id=None)
        op 为 PurchaseOp / RedeemOp / TransferOp；金额、份额可传 str、int 或 Decimal（不收 float）。
        返回 PendingConfirmResult（status="pending_confirm"，带 confirm_token、expires_at、summary）
           或 AcceptedResult（status="accepted"，带 transaction_no、transaction_status、confirm_date、work_order_no）。
        idempotency_key 必填（REST 取请求头 Idempotency-Key；对话里用 session_id 加轮次号），同一个键再次提交
        返回第一次的流水，不新增行。键只在"直接受理"时落库；需要确认时以 confirm_token 为幂等键。
        session_id 传入时，令牌记进 session:{id}:meta，同一会话再发起新操作，旧令牌作废。

    await svc.confirm(principal, confirm_token)
        只用令牌里存下的参数执行，不接受业务参数。返回 AcceptedResult。

    await svc.update_contact(principal, ContactOp(...))
        不需要确认、不要求幂等键。返回 ContactResult（新值已掩码）。

    await svc.get_transaction(principal, transaction_no)
        交易进度：客户只看本人，顾问、经理看名下，风控、管理员看全部。

    ConfirmStore().latest_token(session_id)       # 对话里说"确认"时取会话最新的令牌

拒绝一律抛现有业务异常（统一信封由异常处理器生成）：
    ForbiddenError 403（角色、名下、Agent 能力上限；确认人不是经办人）
    BadRequestError 400（参数、低于起投金额、可赎回份额不足、确认已失效、幂等键已用于其他业务）
    NotFoundError 404（客户、产品、流水不存在）
    BusinessError 1005（适当性不通过，data 为完整的适当性结果）

处理顺序（架构 4.4）：授权 → 幂等键查重（已受理过就直接返回原流水）→ 适当性（只有申购，赎回不做，FR-209）
→ 业务校验 → 是否需要二次确认 → 受理（一个事务：流水 + 留痕工单，赎回冻结份额，转账同时关闭工单）
→ 提交后发布事件（work_order_change；金额 > 5 万的申购、转账再发 large_transaction）。
确认时：Lua 比对经办人并删除令牌 → 再次授权 → 申购再查一次适当性 → 受理。

审计：提交、待确认、受理、确认、拒绝都写 app.audit；账号、户名、手机号等只记掩码值。
"""

from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import BACKEND_ROOT
from app.core.exceptions import AppError, BadRequestError, NotFoundError
from app.core.mask import mask_bank_card, mask_name, mask_phone
from app.core.security.audit import audit
from app.core.security.policy import CustomerResource, authorize
from app.core.security.principal import Principal
from app.model.entities import FinCustomerProfile, FinHoldings, FinProduct, FinTransaction, SysUser
from app.model.events import LargeTransactionPayload, WorkOrderChangePayload
from app.service import events as event_bus
from app.service import workorder_trace as trace
from app.service.confirm_store import ConfirmExpired, ConfirmNotOwner, ConfirmRecord, ConfirmStore
from app.service.profile import cache_delete as profile_cache_delete
from app.service.risk_engine import RiskEngine
from app.service.suitability import SuitabilityService

logger = logging.getLogger("app.order")

_TZ = ZoneInfo("Asia/Shanghai")
CONFIG_PATH = BACKEND_ROOT / "app" / "config_data" / "operation.yaml"

Q2 = Decimal("0.01")
Q4 = Decimal("0.0001")
_MAX_AMOUNT = Decimal("1e16")  # DECIMAL(18,2)
_MAX_SHARES = Decimal("1e14")  # DECIMAL(18,4)

OpType = Literal["purchase", "redeem", "transfer"]
ACTION_BY_OP: dict[str, str] = {
    "purchase": "order.purchase",
    "redeem": "order.redeem",
    "transfer": "order.transfer",
}
TXN_TYPE_BY_OP: dict[str, str] = {"purchase": "申购", "redeem": "赎回", "transfer": "转账"}
ORDER_TYPE_BY_OP: dict[str, str] = {"purchase": "产品申购", "redeem": "产品赎回", "transfer": "资金转账"}
CONTACT_ACTION = "order.contact"
VIEW_ACTION = "transaction.view"

CONFIRM_KEY_PREFIX = "cf:"  # 走确认的操作以 "cf:" + confirm_token 为幂等键；REST 的键不允许含冒号，不会撞上
CUTOFF = time(15, 0)


# ---------------------------------------------------------------------------
# 配置（config_data/operation.yaml）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class OperationConfig:
    purchase_confirm_amount: Decimal
    transfer_confirm_amount: Decimal
    redeem_confirm_shares: Decimal
    large_transaction_amount: Decimal
    confirm_ttl_seconds: int
    share_confirm_enabled: bool
    share_confirm_interval_seconds: int
    demo_confirm_delay_seconds: int
    share_confirm_batch_size: int


def _dec(raw: Any, name: str) -> Decimal:
    try:
        d = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"operation.yaml 的 {name} 不是数值") from exc
    if not d.is_finite() or d < 0:
        raise ValueError(f"operation.yaml 的 {name} 不合法")
    return d


def parse_operation_config(cfg: dict[str, Any]) -> OperationConfig:
    th = cfg["confirm_thresholds"]
    sc = cfg.get("share_confirm") or {}
    return OperationConfig(
        purchase_confirm_amount=_dec(th["purchase_amount"], "purchase_amount"),
        transfer_confirm_amount=_dec(th["transfer_amount"], "transfer_amount"),
        redeem_confirm_shares=_dec(th["redeem_shares"], "redeem_shares"),
        large_transaction_amount=_dec(cfg["large_transaction_amount"], "large_transaction_amount"),
        confirm_ttl_seconds=int(cfg.get("confirm_ttl_seconds", 300)),
        share_confirm_enabled=bool(sc.get("enabled", True)),
        share_confirm_interval_seconds=int(sc.get("interval_seconds", 60)),
        demo_confirm_delay_seconds=int(sc.get("demo_confirm_delay_seconds", 60)),
        share_confirm_batch_size=int(sc.get("batch_size", 200)),
    )


@lru_cache(maxsize=1)
def get_operation_config() -> OperationConfig:
    """读一次后缓存（改配置需重启）。文件缺失或缺键时直接抛错：阈值不能用猜的默认值。"""
    return parse_operation_config(yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# 时间与数值
# ---------------------------------------------------------------------------
def now_bj() -> datetime:
    """北京时间，去掉时区（库里 DATETIME 存北京时间，表设计一）。"""
    return datetime.now(_TZ).replace(tzinfo=None)


def iso_bj(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=_TZ)
    return value.isoformat(timespec="seconds")


def next_trading_day(day: date) -> date:
    """下一个工作日（只跳过周末，不处理节假日，表设计 3.4）。"""
    d = day + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def confirm_date_for(trade_time: datetime) -> date:
    """份额确认日：15:00 前下一交易日，15:00 及之后再顺延一个交易日（与种子数据同一口径）。"""
    first = next_trading_day(trade_time.date())
    return first if trade_time.time() < CUTOFF else next_trading_day(first)


def _parse_decimal(value: Any, field: str, *, places: Decimal, upper: Decimal, unit: str) -> Decimal:
    if isinstance(value, float) or isinstance(value, bool) or value is None:
        raise BadRequestError(data={"errors": [{"field": field, "msg": "请用字符串或整数传入"}]})
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise BadRequestError(data={"errors": [{"field": field, "msg": "不是合法的数值"}]}) from None
    if not d.is_finite() or d <= 0:
        raise BadRequestError(data={"errors": [{"field": field, "msg": "必须大于 0"}]})
    if d != d.quantize(places):
        raise BadRequestError(data={"errors": [{"field": field, "msg": f"最多保留到 {places} {unit}"}]})
    if d >= upper:
        raise BadRequestError(data={"errors": [{"field": field, "msg": "数值过大"}]})
    return d.quantize(places)


def parse_amount(value: Any, field: str = "amount") -> Decimal:
    return _parse_decimal(value, field, places=Q2, upper=_MAX_AMOUNT, unit="元")


def parse_shares(value: Any, field: str = "shares") -> Decimal:
    return _parse_decimal(value, field, places=Q4, upper=_MAX_SHARES, unit="份")


def fmt_amount(d: Decimal) -> str:
    return f"{d:,.2f}"


def fmt_shares(d: Decimal) -> str:
    return f"{d:,.4f}"


def _s(d: Decimal | None) -> str | None:
    return None if d is None else str(d)


# ---------------------------------------------------------------------------
# 入参与结果
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PurchaseOp:
    customer_id: int
    product_id: int
    amount: str | int | Decimal
    op_type: OpType = "purchase"


@dataclass(frozen=True)
class RedeemOp:
    customer_id: int
    product_id: int
    shares: str | int | Decimal
    op_type: OpType = "redeem"


@dataclass(frozen=True)
class TransferOp:
    customer_id: int
    amount: str | int | Decimal
    counterparty_account: str
    counterparty_name: str
    counterparty_region: str | None = None
    op_type: OpType = "transfer"


@dataclass(frozen=True)
class ContactOp:
    customer_id: int
    phone: str | None = None
    email: str | None = None
    address: str | None = None


Op = PurchaseOp | RedeemOp | TransferOp


class PendingConfirm(BaseModel):
    confirm_token: str
    expires_at: str
    summary: str


class PendingConfirmResult(BaseModel):
    status: Literal["pending_confirm"] = "pending_confirm"
    pending_confirm: PendingConfirm


class AcceptedResult(BaseModel):
    status: Literal["accepted"] = "accepted"
    transaction_no: str
    transaction_status: str
    confirm_date: str | None
    work_order_no: str | None


class ContactResult(BaseModel):
    status: Literal["accepted"] = "accepted"
    customer_id: int
    updated_fields: list[str]
    phone: str | None
    email: str | None
    address: str | None
    work_order_no: str


class TransactionProduct(BaseModel):
    product_id: int
    product_code: str
    product_name: str


class TransactionProgress(BaseModel):
    transaction_no: str
    transaction_type: str
    product: TransactionProduct | None
    amount: str | None
    shares: str | None
    status: str
    trade_time: str | None
    confirm_date: str | None
    confirm_time: str | None


SubmitResult = PendingConfirmResult | AcceptedResult


# ---------------------------------------------------------------------------
# 规范化后的业务参数（存进确认记录的也是它）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Normalized:
    op_type: str
    customer_id: int
    product_id: int | None = None
    amount: Decimal | None = None
    shares: Decimal | None = None
    counterparty_account: str | None = None
    counterparty_name: str | None = None
    counterparty_region: str | None = None

    def to_params(self) -> dict[str, Any]:
        return {
            "customer_id": self.customer_id,
            "product_id": self.product_id,
            "amount": _s(self.amount),
            "shares": _s(self.shares),
            "counterparty_account": self.counterparty_account,
            "counterparty_name": self.counterparty_name,
            "counterparty_region": self.counterparty_region,
        }

    @classmethod
    def from_record(cls, rec: ConfirmRecord) -> _Normalized:
        p = rec.params
        return cls(
            op_type=rec.op_type,
            customer_id=int(p["customer_id"]),
            product_id=int(p["product_id"]) if p.get("product_id") is not None else None,
            amount=Decimal(p["amount"]) if p.get("amount") is not None else None,
            shares=Decimal(p["shares"]) if p.get("shares") is not None else None,
            counterparty_account=p.get("counterparty_account"),
            counterparty_name=p.get("counterparty_name"),
            counterparty_region=p.get("counterparty_region"),
        )

    def audit_fields(self) -> dict[str, Any]:
        """审计用的参数摘要：账号只留后 4 位，户名只留姓。"""
        return {
            "op_type": self.op_type,
            "customer_id": self.customer_id,
            "product_id": self.product_id,
            "amount": _s(self.amount),
            "shares": _s(self.shares),
            "counterparty_account": mask_bank_card(self.counterparty_account),
            "counterparty_name": mask_name(self.counterparty_name),
        }


_ACCOUNT_RE = re.compile(r"^[0-9A-Za-z-]{4,64}$")
_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


def _bad(field: str, msg: str) -> BadRequestError:
    return BadRequestError(data={"errors": [{"field": field, "msg": msg}]})


def _require_id(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _bad(field, "必须是正整数")
    return value


def normalize(op: Op) -> _Normalized:
    """业务参数的服务端校验（Agent 调用不经 Pydantic，这里再校验一遍）。"""
    customer_id = _require_id(op.customer_id, "customer_id")
    if isinstance(op, PurchaseOp):
        product_id = _require_id(op.product_id, "product_id")
        return _Normalized("purchase", customer_id, product_id, amount=parse_amount(op.amount))
    if isinstance(op, RedeemOp):
        product_id = _require_id(op.product_id, "product_id")
        return _Normalized("redeem", customer_id, product_id, shares=parse_shares(op.shares))
    if isinstance(op, TransferOp):
        account = (op.counterparty_account or "").strip()
        name = (op.counterparty_name or "").strip()
        region = (op.counterparty_region or "").strip() or None
        if not _ACCOUNT_RE.match(account):
            raise _bad("counterparty_account", "对手方账号须为 4–64 位数字、字母或连字符")
        if not 1 <= len(name) <= 128:
            raise _bad("counterparty_name", "对手方户名不能为空，最长 128 字")
        if region is not None and len(region) > 64:
            raise _bad("counterparty_region", "最长 64 字")
        return _Normalized(
            "transfer",
            customer_id,
            amount=parse_amount(op.amount),
            counterparty_account=account,
            counterparty_name=name,
            counterparty_region=region,
        )
    raise TypeError(f"不支持的业务操作：{type(op).__name__}")


def mask_email(value: str | None) -> str | None:
    """邮箱：用户名只留首字符，域名保留，如 z***@example.com。"""
    if not value or "@" not in value:
        return value
    local, domain = value.split("@", 1)
    return f"{local[:1]}***@{domain}"


def mask_address(value: str | None) -> str | None:
    """地址：只留前 6 个字（大致到区县），其余遮住。"""
    if not value:
        return value
    return value[:6] + "****" if len(value) > 6 else value[:1] + "****"


# ---------------------------------------------------------------------------
# 服务
# ---------------------------------------------------------------------------
class OrderService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        store: ConfirmStore | None = None,
        via_agent: str | None = None,
        config: OperationConfig | None = None,
    ) -> None:
        self.db = db
        self.config = config or get_operation_config()
        self.store = store or ConfirmStore(ttl_seconds=self.config.confirm_ttl_seconds)
        self.via_agent = via_agent

    # -- 授权 -----------------------------------------------------------------
    async def _authorize(self, principal: Principal, action: str, customer_id: int) -> None:
        await authorize(principal, action, CustomerResource(customer_id), self.via_agent, db=self.db)

    def _audit(self, event: str, principal: Principal, n: _Normalized | None = None, **fields: Any) -> None:
        audit(
            event,
            user_id=principal.user_id,
            role=str(principal.role) if principal.role else None,
            via_agent=self.via_agent,
            **(n.audit_fields() if n else {}),
            **fields,
        )

    # -- 提交 -----------------------------------------------------------------
    async def submit(
        self,
        principal: Principal,
        op: Op,
        *,
        idempotency_key: str,
        session_id: str | None = None,
    ) -> SubmitResult:
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 64:
            raise _bad("Idempotency-Key", "缺少幂等键或长度超过 64")
        if isinstance(op, (PurchaseOp, RedeemOp, TransferOp)):
            await self._authorize(principal, ACTION_BY_OP[op.op_type], _require_id(op.customer_id, "customer_id"))
        n = normalize(op)
        self._audit("order.submit", principal, n, idempotency_key=idempotency_key, session_id=session_id)
        try:
            existing = await self._find_by_key(idempotency_key)
            if existing is not None:
                return await self._replay(principal, n, existing, idempotency_key)

            customer = await self._get_customer(n.customer_id)
            summary = await self._validate(n, customer)
            if self._needs_confirm(n):
                record = await self.store.issue(
                    op_type=n.op_type,
                    params=n.to_params(),
                    operator_id=principal.user_id,
                    session_id=session_id,
                    summary=summary,
                )
                self._audit("order.pending_confirm", principal, n, session_id=session_id, result="pending_confirm")
                return PendingConfirmResult(
                    pending_confirm=PendingConfirm(
                        confirm_token=record.token, expires_at=record.expires_at, summary=summary
                    )
                )
            return await self._accept(principal, n, idempotency_key)
        except AppError as exc:
            self._audit("order.rejected", principal, n, stage="submit", code=exc.code, reason=exc.message)
            raise

    # -- 确认 -----------------------------------------------------------------
    async def confirm(self, principal: Principal, confirm_token: str) -> AcceptedResult:
        if not isinstance(confirm_token, str) or not 1 <= len(confirm_token) <= 128:
            raise ConfirmExpired()
        try:
            record = await self.store.consume(confirm_token, principal.user_id)
        except (ConfirmExpired, ConfirmNotOwner) as exc:
            self._audit("order.rejected", principal, stage="confirm", code=exc.code, reason=exc.message)
            raise
        n = _Normalized.from_record(record)
        self._audit("order.confirm", principal, n, session_id=record.session_id)
        try:
            # 令牌已删除：之后任何一步不过，都要重新发起
            await self._authorize(principal, ACTION_BY_OP[n.op_type], n.customer_id)
            customer = await self._get_customer(n.customer_id)
            await self._validate(n, customer)  # 申购在这里再查一次适当性（两次之间画像可能变了）
            return await self._accept(principal, n, CONFIRM_KEY_PREFIX + confirm_token)
        except AppError as exc:
            self._audit("order.rejected", principal, n, stage="confirm", code=exc.code, reason=exc.message)
            raise

    # -- 校验 -----------------------------------------------------------------
    async def _get_customer(self, customer_id: int) -> SysUser:
        user = await self.db.get(SysUser, customer_id)
        if user is None or user.user_type != "CUSTOMER":
            raise NotFoundError("客户不存在")
        return user

    async def _validate(self, n: _Normalized, customer: SysUser) -> str:
        """业务校验，返回二次确认文案。"""
        who = mask_name(customer.real_name) or ""
        if n.op_type == "purchase":
            assert n.product_id is not None and n.amount is not None
            await SuitabilityService.ensure_suitable(n.customer_id, n.product_id, self.db)
            product = await self.db.get(FinProduct, n.product_id)
            if product is None:  # pragma: no cover - ensure_suitable 已判定
                raise NotFoundError("产品不存在")
            if product.nav is None or product.nav <= 0:
                raise BadRequestError("产品暂无净值，暂不能申购")
            if n.amount < product.min_amount:
                raise BadRequestError(f"申购金额低于起投金额 {fmt_amount(product.min_amount)} 元")
            return f"为客户 {who} 申购 {product.product_name}（{product.product_code}）{fmt_amount(n.amount)} 元"
        if n.op_type == "redeem":
            assert n.product_id is not None and n.shares is not None
            product = await self.db.get(FinProduct, n.product_id)
            if product is None:
                raise NotFoundError("产品不存在")
            holding = await self._get_holding(n.customer_id, n.product_id)
            available = Decimal(0)
            if holding is not None and holding.status == "持有中":
                available = holding.shares - holding.frozen_shares
            if available < n.shares:
                raise BadRequestError(f"可赎回份额不足，当前可赎回 {fmt_shares(available)} 份")
            return f"为客户 {who} 赎回 {product.product_name}（{product.product_code}）{fmt_shares(n.shares)} 份"
        assert n.amount is not None
        account_tail = (n.counterparty_account or "")[-4:]
        return (
            f"为客户 {who} 转出 {fmt_amount(n.amount)} 元至 {mask_name(n.counterparty_name)}"
            f"（账号尾号 {account_tail}）"
        )

    def _needs_confirm(self, n: _Normalized) -> bool:
        c = self.config
        if n.op_type == "purchase":
            return n.amount is not None and n.amount > c.purchase_confirm_amount
        if n.op_type == "transfer":
            return n.amount is not None and n.amount > c.transfer_confirm_amount
        return n.shares is not None and n.shares > c.redeem_confirm_shares

    async def _get_holding(self, customer_id: int, product_id: int) -> FinHoldings | None:
        return (
            await self.db.scalars(
                select(FinHoldings).where(FinHoldings.customer_id == customer_id, FinHoldings.product_id == product_id)
            )
        ).first()

    # -- 幂等 -----------------------------------------------------------------
    async def _find_by_key(self, key: str, *, lock: bool = False) -> FinTransaction | None:
        stmt = select(FinTransaction).where(FinTransaction.idempotency_key == key)
        if lock:
            # 锁定读取看得到其他事务刚提交的行（可重复读的快照看不到）
            stmt = stmt.with_for_update(read=True)
        return (await self.db.scalars(stmt.execution_options(populate_existing=True))).first()

    async def _replay(
        self, principal: Principal, n: _Normalized, txn: FinTransaction, key: str
    ) -> AcceptedResult:
        if (
            txn.transaction_type != TXN_TYPE_BY_OP[n.op_type]
            or txn.customer_id != n.customer_id
            or txn.operator_id != principal.user_id
        ):
            raise BadRequestError("幂等键已用于其他业务，请重新生成")
        result = await self._accepted_result(txn)
        self._audit(
            "order.replayed", principal, n, idempotency_key=key, transaction_no=txn.transaction_no, result="replayed"
        )
        return result

    async def _accepted_result(self, txn: FinTransaction) -> AcceptedResult:
        order = await trace.find_trace_order_for_transaction(self.db, txn.id)
        return AcceptedResult(
            transaction_no=txn.transaction_no,
            transaction_status=txn.status,
            confirm_date=txn.confirm_date.isoformat() if txn.confirm_date else None,
            work_order_no=order.work_order_no if order else None,
        )

    # -- 受理 -----------------------------------------------------------------
    async def _accept(self, principal: Principal, n: _Normalized, key: str) -> AcceptedResult:
        existing = await self._find_by_key(key)
        if existing is not None:
            return await self._replay(principal, n, existing, key)

        now = now_bj()
        is_transfer = n.op_type == "transfer"
        txn = FinTransaction(
            transaction_no=f"T{now:%Y%m%d%H%M%S}{secrets.token_hex(4)}",
            idempotency_key=key,
            customer_id=n.customer_id,
            product_id=n.product_id,
            transaction_type=TXN_TYPE_BY_OP[n.op_type],
            direction="转出" if is_transfer else None,
            fund_channel="账户",
            amount=n.amount,  # 赎回受理时为空
            shares=n.shares,  # 申购受理时为空
            fee=Decimal("0.00"),
            status="已确认" if is_transfer else "待确认",
            operator_id=principal.user_id,
            counterparty_account=n.counterparty_account,
            counterparty_name=n.counterparty_name,
            counterparty_region=n.counterparty_region,
            source="业务操作",
            trade_time=now,
            confirm_date=None if is_transfer else confirm_date_for(now),
            confirm_time=now if is_transfer else None,
        )
        changes: list[WorkOrderChangePayload] = []
        try:
            async with self.db.begin_nested():
                self.db.add(txn)
                await self.db.flush()
                if n.op_type == "redeem":
                    await self._freeze(n)
                order, created = await trace.create_trace_order(
                    self.db,
                    order_type=ORDER_TYPE_BY_OP[n.op_type],
                    customer_id=n.customer_id,
                    submitter_id=principal.user_id,
                    transaction_id=txn.id,
                    biz_content={"transaction_no": txn.transaction_no, **_biz_summary(n)},
                    now=now.replace(tzinfo=_TZ),
                )
                changes.extend(created)
                if is_transfer:
                    changes.extend(
                        await trace.close_trace_order(self.db, order, note="转账受理成功", now=now.replace(tzinfo=_TZ))
                    )
        except IntegrityError as exc:
            if "uk_idempotency_key" not in str(exc.orig):
                raise
            # 并发撞键：另一笔已先插入，查回原流水
            dup = await self._find_by_key(key, lock=True)
            if dup is None:
                raise
            return await self._replay(principal, n, dup, key)
        await self.db.commit()

        result = AcceptedResult(
            transaction_no=txn.transaction_no,
            transaction_status=txn.status,
            confirm_date=txn.confirm_date.isoformat() if txn.confirm_date else None,
            work_order_no=order.work_order_no,
        )
        self._audit(
            "order.accepted",
            principal,
            n,
            transaction_no=txn.transaction_no,
            work_order_no=order.work_order_no,
            result="accepted",
        )
        # 以下都在提交之后：事务回滚时不会走到这里
        await trace.publish_changes(changes)
        if (
            n.op_type in ("purchase", "transfer")
            and n.amount is not None
            and n.amount > self.config.large_transaction_amount
        ):
            await event_bus.publish_event(
                "large_transaction",
                "operator",
                LargeTransactionPayload(
                    transaction_id=txn.id,
                    transaction_no=txn.transaction_no,
                    customer_id=txn.customer_id,
                    transaction_type=txn.transaction_type,
                    amount=str(n.amount),
                    operator_id=principal.user_id,
                ),
            )
        # 逐笔风控监测（架构 4.5）：受理已提交，监测失败只记日志，不影响已受理的业务（补偿扫描会补跑）
        try:
            await RiskEngine(self.db).monitor(txn.id)
        except Exception:  # noqa: BLE001
            logger.exception("受理后风控监测失败 transaction_no=%s", txn.transaction_no)
        return result

    async def _freeze(self, n: _Normalized) -> None:
        """条件更新冻结份额：可赎回份额不足时影响 0 行（表设计 3.5），不先读后写。"""
        res = await self.db.execute(
            update(FinHoldings)
            .where(
                FinHoldings.customer_id == n.customer_id,
                FinHoldings.product_id == n.product_id,
                FinHoldings.status == "持有中",
                FinHoldings.shares - FinHoldings.frozen_shares >= n.shares,
            )
            .values(frozen_shares=FinHoldings.frozen_shares + n.shares)
            .execution_options(synchronize_session=False)
        )
        if res.rowcount != 1:
            raise BadRequestError("可赎回份额不足")

    # -- 联系信息 -------------------------------------------------------------
    async def update_contact(self, principal: Principal, op: ContactOp) -> ContactResult:
        customer_id = _require_id(op.customer_id, "customer_id")
        await self._authorize(principal, CONTACT_ACTION, customer_id)
        changes_in: dict[str, str] = {}
        for field, value in (("phone", op.phone), ("email", op.email), ("address", op.address)):
            if value is not None and str(value).strip():
                changes_in[field] = str(value).strip()
        try:
            if not changes_in:
                raise BadRequestError("手机号、邮箱、地址至少填写一项")
            if "phone" in changes_in and not _PHONE_RE.match(changes_in["phone"]):
                raise _bad("phone", "手机号格式不正确")
            if "email" in changes_in and (len(changes_in["email"]) > 128 or not _EMAIL_RE.match(changes_in["email"])):
                raise _bad("email", "邮箱格式不正确")
            if "address" in changes_in and len(changes_in["address"]) > 255:
                raise _bad("address", "地址最长 255 字")

            user = await self._get_customer(customer_id)
            profile = (
                await self.db.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id))
            ).first()
            if profile is None:  # pragma: no cover - 授权已要求名下画像存在
                raise NotFoundError("客户画像不存在")

            now = now_bj()
            labels = {"phone": "手机号", "email": "邮箱", "address": "地址"}
            masked = {"phone": mask_phone, "email": mask_email, "address": mask_address}
            sub_type = (labels[next(iter(changes_in))] + "变更") if len(changes_in) == 1 else "联系信息变更"
            changes: list[WorkOrderChangePayload] = []
            async with self.db.begin_nested():
                for field, value in changes_in.items():
                    setattr(user, field, value)
                profile.identity_changed_at = now  # RW-015
                order, created = await trace.create_trace_order(
                    self.db,
                    order_type="信息变更",
                    customer_id=customer_id,
                    submitter_id=principal.user_id,
                    sub_type=sub_type,
                    # 工单里只放掩码值，不放明文
                    biz_content={f: masked[f](v) for f, v in changes_in.items()},
                    now=now.replace(tzinfo=_TZ),
                )
                changes.extend(created)
                changes.extend(
                    await trace.close_trace_order(self.db, order, note="信息变更已写入", now=now.replace(tzinfo=_TZ))
                )
            await self.db.commit()
        except AppError as exc:
            self._audit(
                "order.rejected",
                principal,
                stage="contact",
                customer_id=customer_id,
                fields=sorted(changes_in),
                code=exc.code,
                reason=exc.message,
            )
            raise

        # 画像缓存里有掩码手机号：写库后删缓存（Cache-Aside）
        await profile_cache_delete(customer_id)
        self._audit(
            "order.contact_updated",
            principal,
            customer_id=customer_id,
            fields=sorted(changes_in),
            work_order_no=order.work_order_no,
            result="accepted",
        )
        await trace.publish_changes(changes)
        return ContactResult(
            customer_id=customer_id,
            updated_fields=sorted(changes_in),
            phone=mask_phone(user.phone),
            email=mask_email(user.email),
            address=mask_address(user.address),
            work_order_no=order.work_order_no,
        )

    # -- 交易进度 -------------------------------------------------------------
    async def get_transaction(self, principal: Principal, transaction_no: str) -> TransactionProgress:
        txn = (
            await self.db.scalars(select(FinTransaction).where(FinTransaction.transaction_no == transaction_no))
        ).first()
        if txn is None:
            raise NotFoundError("交易不存在")
        await self._authorize(principal, VIEW_ACTION, txn.customer_id)
        product = await self.db.get(FinProduct, txn.product_id) if txn.product_id else None
        return TransactionProgress(
            transaction_no=txn.transaction_no,
            transaction_type=txn.transaction_type,
            product=TransactionProduct(
                product_id=product.id, product_code=product.product_code, product_name=product.product_name
            )
            if product
            else None,
            amount=_s(txn.amount),
            shares=_s(txn.shares),
            status=txn.status,
            trade_time=iso_bj(txn.trade_time),
            confirm_date=txn.confirm_date.isoformat() if txn.confirm_date else None,
            confirm_time=iso_bj(txn.confirm_time),
        )


def _biz_summary(n: _Normalized) -> dict[str, Any]:
    """留痕工单的业务内容：金额、份额和掩码后的对手方，不放明文账号。"""
    out: dict[str, Any] = {"product_id": n.product_id, "amount": _s(n.amount), "shares": _s(n.shares)}
    if n.op_type == "transfer":
        out.update(
            counterparty_account=mask_bank_card(n.counterparty_account),
            counterparty_name=mask_name(n.counterparty_name),
            counterparty_region=n.counterparty_region,
        )
    return out


__all__ = [
    "AcceptedResult",
    "ContactOp",
    "ContactResult",
    "OperationConfig",
    "OrderService",
    "PendingConfirm",
    "PendingConfirmResult",
    "PurchaseOp",
    "RedeemOp",
    "TransactionProgress",
    "TransferOp",
    "confirm_date_for",
    "get_operation_config",
]
