"""风控接口（API 2.8，FR-601、FR-602、FR-605）。

监测（POST /api/risk/monitor）请求两种（二选一）：
- {"transaction_id": 512}：监测一笔已有流水；
- 一笔新交易的字段（customer_id、transaction_type、amount 等）：写入 source=监测提交 的流水并监测。
同一流水再次提交，返回 already_monitored=true 和当时的结果，不重复产生预警。

预警：GET /api/risk/alerts 列表、GET /api/risk/alert/{alert_id} 详情（风、管，alert.view）；
PUT /api/risk/alert/{alert_id}/handle 处置（只有风，alert.handle / alert.report）。
权限：风控专员、管理员；对象级仍走 authorize + CustomerResource。处置与报送只有风控专员。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.operation.common import MAX_ID, Amount, CustomerId, OperationIn, ProductId, Shares, check_body_user
from app.core.database import get_db
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.responses.responses import ApiResponse, PageData, PageParams, ok
from app.core.security.audit import audit
from app.core.security.policy import CustomerResource, authorize, require_permission
from app.core.security.principal import Principal, get_principal
from app.model.entities import FinTransaction
from app.rules import build_rules, get_rules_config
from app.service import alert as alert_svc
from app.service.risk_engine import NewTransaction, RiskEngine, now_bj

router = APIRouter(tags=["风控"])
_TZ = ZoneInfo("Asia/Shanghai")
ACTION = "risk.monitor"


@router.get("/api/risk/rules", response_model=ApiResponse[dict[str, Any]], summary="查询风控规则台账")
async def list_risk_rules(_: Principal = Depends(require_permission("alert.view"))):
    """只展示实际注册并加载的规则；当前引擎不支持停用单条规则。"""
    config = get_rules_config()
    rules = build_rules(config)
    return ok({
        "rule_version": config.rule_version,
        "items": [
            {
                "rule_id": rule.rule_id,
                "name": rule.spec.name,
                "condition": (type(rule).__doc__ or "").strip() or rule.spec.name,
                "parameters": rule.spec.params,
                "risk_level": rule.spec.risk_level,
                "enabled": True,
            }
            for rule in rules
        ],
        "total": len(rules),
    })

# 新交易模式下的业务字段；transaction_id 模式下不能出现
_NEW_FIELDS = (
    "customer_id",
    "transaction_type",
    "direction",
    "amount",
    "shares",
    "timestamp",
    "counterparty_account",
    "counterparty_name",
    "counterparty_region",
    "fund_channel",
    "payer_name",
    "product_id",
)


class MonitorIn(OperationIn):
    transaction_id: int | None = Field(default=None, ge=1, le=MAX_ID, description="监测一笔已有流水时填写")
    customer_id: CustomerId | None = None
    transaction_type: Literal["申购", "赎回", "转账", "分红", "定投"] | None = None
    direction: Literal["转入", "转出"] | None = None
    amount: Amount | None = None
    shares: Shares | None = None
    timestamp: datetime | None = Field(default=None, description="交易时间 ISO 8601；不带时区按北京时间；不传取当前")
    counterparty_account: str | None = Field(default=None, max_length=64)
    counterparty_name: str | None = Field(default=None, max_length=128)
    counterparty_region: str | None = Field(default=None, max_length=64)
    fund_channel: Literal["账户", "现金"] = "账户"
    payer_name: str | None = Field(default=None, max_length=64)
    product_id: ProductId | None = None

    @model_validator(mode="after")
    def _one_mode(self) -> MonitorIn:
        given = self.model_fields_set & set(_NEW_FIELDS)
        if self.transaction_id is not None:
            if given:
                raise ValueError("transaction_id 与新交易字段只能二选一")
        elif self.customer_id is None or self.transaction_type is None:
            raise ValueError("请填写 transaction_id，或提交新交易的 customer_id 与 transaction_type")
        return self


def _beijing(value: datetime | None) -> datetime:
    if value is None:
        return now_bj()
    if value.tzinfo is not None:
        value = value.astimezone(_TZ).replace(tzinfo=None)
    return value.replace(microsecond=0)


def _blank_to_none(value: str | None) -> str | None:
    return (value or "").strip() or None


@router.post("/api/risk/monitor", response_model=ApiResponse[dict[str, Any]], summary="提交交易并监测")
async def monitor(
    body: MonitorIn,
    principal: Principal = Depends(require_permission(ACTION)),
    db: AsyncSession = Depends(get_db),
):
    """返回 {transaction_id, already_monitored, hits, alert}；没有命中时 hits 为空、alert 为 null。"""
    check_body_user(body, principal)
    engine = RiskEngine(db)
    if body.transaction_id is not None:
        txn = await db.get(FinTransaction, body.transaction_id)
        if txn is None:
            raise NotFoundError("交易不存在")
        await authorize(principal, ACTION, CustomerResource(txn.customer_id), db=db)
        result = await engine.monitor(body.transaction_id)
    else:
        assert body.customer_id is not None and body.transaction_type is not None  # 校验器已保证
        await authorize(principal, ACTION, CustomerResource(body.customer_id), db=db)
        result = await engine.submit_and_monitor(
            NewTransaction(
                customer_id=body.customer_id,
                transaction_type=body.transaction_type,
                trade_time=_beijing(body.timestamp),
                operator_id=principal.user_id,
                amount=body.amount,
                shares=body.shares,
                product_id=body.product_id,
                direction=body.direction,
                fund_channel=body.fund_channel,
                counterparty_account=_blank_to_none(body.counterparty_account),
                counterparty_name=_blank_to_none(body.counterparty_name),
                counterparty_region=_blank_to_none(body.counterparty_region),
                payer_name=_blank_to_none(body.payer_name),
            )
        )
    audit(
        "risk.monitor",
        user_id=principal.user_id,
        role=str(principal.role) if principal.role else None,
        transaction_id=result.transaction_id,
        already_monitored=result.already_monitored,
        rule_ids=[h.rule_id for h in result.hits],
        alert_id=result.alert.alert_id if result.alert else None,
    )
    return ok(result.model_dump())


# ---------------------------------------------------------------------------
# 预警（API 2.8，FR-605）
# ---------------------------------------------------------------------------
ALERT_VIEW = "alert.view"
# 处置动作 → 权限码（API 2.8、第三节权限总表：处置与模拟报送只有风控专员）
ACTION_PERMISSION = {"start": "alert.handle", "confirm": "alert.handle", "dismiss": "alert.handle",
                     "report": "alert.report"}
ALERT_LEVELS = ("blue", "yellow", "red")
ALERT_STATUSES = ("未处理", "处理中", "已确认", "已排除")
ALERT_SOURCES = ("规则命中", "可疑意图")


class AlertHandleIn(BaseModel):
    action: Literal["start", "confirm", "dismiss", "report"]
    handle_result: str | None = Field(default=None, max_length=1000, description="确认或排除时必填的处置结论")


@router.get("/api/risk/alerts", response_model=ApiResponse[PageData[dict[str, Any]]], summary="预警列表")
async def list_alerts(
    page: PageParams = Depends(),
    level: Literal["blue", "yellow", "red"] | None = Query(default=None),
    status: Literal["未处理", "处理中", "已确认", "已排除"] | None = Query(default=None),
    source: Literal["规则命中", "可疑意图"] | None = Query(default=None),
    customer_id: int | None = Query(default=None, ge=1),
    date_from: datetime | None = Query(default=None, description="ISO 8601；不带时区按北京时间"),
    date_to: datetime | None = Query(default=None, description="ISO 8601；不带时区按北京时间"),
    principal: Principal = Depends(require_permission(ALERT_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    items, total = await alert_svc.list_alerts(
        db,
        level=level,
        status=status,
        source=source,
        customer_id=customer_id,
        date_from=_beijing(date_from) if date_from else None,
        date_to=_beijing(date_to) if date_to else None,
        offset=page.offset,
        limit=page.page_size,
    )
    if customer_id is not None:
        await authorize(principal, ALERT_VIEW, CustomerResource(customer_id), db=db)
    return ok(PageData[dict[str, Any]](items=items, total=total, page=page.page, page_size=page.page_size))


@router.get("/api/risk/alert/{alert_id}", response_model=ApiResponse[dict[str, Any]], summary="预警详情")
async def alert_detail(
    alert_id: int = Path(ge=1, le=MAX_ID),
    principal: Principal = Depends(require_permission(ALERT_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    detail = await alert_svc.get_alert_detail(db, alert_id)
    customer = detail["customer"]["customer_id"]
    if customer is not None:
        await authorize(principal, ALERT_VIEW, CustomerResource(customer), db=db)
    return ok(detail)


@router.put("/api/risk/alert/{alert_id}/handle", response_model=ApiResponse[dict[str, Any]], summary="处置预警")
async def handle_alert(
    body: AlertHandleIn,
    alert_id: int = Path(ge=1, le=MAX_ID),
    principal: Principal = Depends(get_principal),  # 权限码按 action 而定，在函数体内判定
    db: AsyncSession = Depends(get_db),
):
    action = body.action
    permission = ACTION_PERMISSION.get(action)
    if permission is None:  # pragma: no cover - Literal 已限定
        raise BadRequestError(f"未知的处置操作：{action}")
    await authorize(principal, permission, db=db)
    detail = await alert_svc.get_alert_detail(db, alert_id)  # 不存在时 404，在授权之后、处置之前
    customer = detail["customer"]["customer_id"]
    if customer is not None:
        await authorize(principal, permission, CustomerResource(customer), db=db)
    result = await alert_svc.handle_alert(
        db, principal, alert_id=alert_id, action=action, handle_result=body.handle_result
    )
    audit(
        f"alert.{action}",
        user_id=principal.user_id,
        role=str(principal.role) if principal.role else None,
        alert_id=alert_id,
        alert_no=result["alert_no"],
        status=result["status"],
        report_status=result["report_status"],
    )
    return ok(result)
