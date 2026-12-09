"""业务操作子图的节点（OQ-39）。连线见 graph.py。

每个节点是 async (state, runtime) -> 部分状态，依赖从 runtime.context.ctx（AgentContext）取。
判定类节点（authorize、resolve_customer、resolve_product、check_params、execute、confirm）把结论写进 outcome，
由条件边决定下一步；输出类节点（ask_more_info、disambiguate_customer、choose_product、await_confirm、accepted、
reject、clarify、no_pending）定下本轮的 status 和跨轮状态怎么处理；finish 写回 Redis 并产出 state["result"]。

边界（架构 4.2、4.4，OQ-39"框架只负责编排"）：
- 授权只调用 policy.authorize；申购、赎回、转账、联系信息的授权、适当性、二次确认、幂等全在 OrderService，
  这里只调用它。工单走 service/workorder.create_work_order，调用前与 POST /api/workorder 一样先 authorize；
  产品查询走 ProductService。
- 业务异常（403、400、404、1005）一律转成 status=rejected 并带 code 和原因，不假装成功；其他异常照常向上抛。
- 回复里的客户姓名一律用 mask_name；响应的 params 按字段掩码。
"""

# ruff: noqa: E501  话术拼接与返回字典的长行不折行，保持可读
from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

from langgraph.runtime import Runtime
from sqlalchemy import select

from app.ai.agents.base import AgentContext, HandlerResult
from app.ai.memory.short_term import ShortTermMemory
from app.ai.prompts import operator as prompts
from app.ai.workflows.base_graph import AgentRun
from app.ai.workflows.operator.state import FLOW_KEYS, FlowStore, OperatorState
from app.ai.workflows.operator.tools import (
    SPEC_BY_INTENT,
    WORK_ORDER_TYPES,
    IntentSpec,
    missing_fields,
    number_in_text,
)
from app.core.exceptions import AppError, BadRequestError, ForbiddenError, NotFoundError
from app.core.mask import mask_bank_card, mask_name, mask_phone, phone_tail
from app.core.security.policy import CustomerResource, authorize
from app.model.entities import FinHoldings, FinProduct, FinTransaction, SysUser
from app.service import workorder as workorder_svc
from app.service.confirm_store import EXPIRED_MESSAGE, ConfirmStore
from app.service.order import (
    AcceptedResult,
    ContactOp,
    OrderService,
    PendingConfirmResult,
    PurchaseOp,
    RedeemOp,
    TransferOp,
    get_operation_config,
    mask_address,
    mask_email,
)
from app.service.product import ProductService
from app.service.risk_engine import RiskEngine

logger = logging.getLogger("app.agent.operator")

CANDIDATE_LIMIT = 10  # 候选最多列几个
SAME_NAME_LIMIT = 20  # 同名客户最多取几个再逐个授权
PRODUCT_LOOKUP_LIMIT = 50
PRODUCT_QUERY_LIMIT = 10
WORKORDER_QUERY_LIMIT = 10
CONFIRM_ACTION = "POST /api/operation/confirm"

# 响应 params 里按字段掩码（API 2.2：已抽取的参数，已脱敏）
_PARAM_MASKS = {
    "customer_name": mask_name,
    "counterparty_name": mask_name,
    "counterparty_account": mask_bank_card,
    "phone": mask_phone,
    "email": mask_email,
    "address": mask_address,
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _ctx(runtime: Runtime[AgentRun]) -> AgentContext:
    return runtime.context.ctx


def _agent_name(runtime: Runtime[AgentRun]) -> str:
    return runtime.context.agent.name


def _confirm_store(ctx: AgentContext) -> ConfirmStore:
    store = getattr(ctx.agent, "confirm_store", None)
    return store if isinstance(store, ConfirmStore) else ConfirmStore(ttl_seconds=get_operation_config().confirm_ttl_seconds)


def _memory(ctx: AgentContext) -> ShortTermMemory:
    return ctx.agent.memory


def _spec(state: OperatorState) -> IntentSpec:
    return SPEC_BY_INTENT[state["flow_intent"]]  # type: ignore[index]


def idempotency_key(session_id: str, turn_no: int) -> str:
    """对话里直接受理的幂等键：会话 ID 加轮次号（架构 4.4），不超过 64 位。

    以 "op:" 开头：REST 的键不允许冒号，确认走的键以 "cf:" 开头，三者不会相撞。会话 ID 太长时取它的哈希。
    """
    key = f"op:{session_id}:{turn_no}"
    if len(key) <= 64:
        return key
    return f"op:{hashlib.sha256(session_id.encode()).hexdigest()[:40]}:{turn_no}"


def masked_params(state: OperatorState) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (state.get("params") or {}).items():
        fn = _PARAM_MASKS.get(key)
        out[key] = fn(value) if fn else value
    if state.get("customer_id"):
        out["customer_id"] = state["customer_id"]
    if state.get("product_id"):
        out["product_id"] = state["product_id"]
    return out


def _record(ctx: AgentContext, tool: str, status: str, start: float) -> None:
    ctx.tool_calls.append({"tool": tool, "status": status, "execution_time_ms": int((time.perf_counter() - start) * 1000)})


def _ask(question: str, missing: list[str]) -> dict[str, Any]:
    return {"outcome": "ask", "question": question, "missing": missing}


def _reject(code: int | None, reply: str) -> dict[str, Any]:
    return {"outcome": "reject", "code": code, "reply": reply}


def _reject_from(exc: AppError) -> dict[str, Any]:
    reason = exc.message
    errors = exc.data.get("errors") if isinstance(exc.data, dict) else None
    if errors:
        reason = "；".join(f"{e.get('field')}：{e.get('msg')}" for e in errors if isinstance(e, dict)) or reason
    logger.info("业务操作被拒: code=%s reason=%s", exc.code, reason)
    return _reject(exc.code, prompts.REJECTED_TEXT.format(reason=reason))


async def _in_scope(ctx: AgentContext, spec: IntentSpec, customer_id: int, agent: str) -> bool:
    """对象级范围复用 authorize（顾问看 advisor_id、经理看 manager_id、风控管理员看全部）。"""
    try:
        await authorize(ctx.principal, spec.permission, CustomerResource(customer_id), via_agent=agent, db=ctx.db)
    except ForbiddenError:
        return False
    return True


# ---------------------------------------------------------------------------
# 抽参：把 classify_intent 的理解结果并进跨轮状态
# ---------------------------------------------------------------------------
async def extract(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    data = state["intent"].data
    u = data["understanding"]
    saved: dict[str, Any] = data.get("saved") or {}
    base: dict[str, Any] = {k: saved.get(k) for k in FLOW_KEYS}
    base["params"] = dict(saved.get("params") or {})

    if u.route in ("confirm", "cancel", "unknown"):
        return {**base, "route": u.route}

    if u.route == "select":
        key = "customer_id" if saved.get("awaiting") == "customer" else "product_id"
        return {
            **base,
            "route": "select",
            key: int(u.picked[key]),
            "awaiting": None,
            "candidates": [],
            "question": None,
            "missing": [],
        }

    spec = SPEC_BY_INTENT[u.intent]
    # 正在办理同一项业务（补参数、选候选途中、或待确认时改参数）就合并参数；换了业务则丢弃旧状态
    continuing = saved.get("flow_intent") == spec.intent and bool(saved.get("awaiting"))
    old: dict[str, Any] = dict(saved.get("params") or {}) if continuing else {}
    args = dict(u.args)
    if u.llm_outcome is not None:
        # 金额、份额在本轮原话里找不到出处，又不是上一轮已有的值：视为 LLM 编造，丢弃后追问（FR-502 不自行补值）
        for name in spec.numeric:
            if name in args and args[name] != old.get(name) and not number_in_text(args[name], state.get("message") or ""):
                logger.info("丢弃原话里没有出现的数值参数: %s", name)
                args.pop(name)
    params = {**old, **args}
    update: dict[str, Any] = {
        "route": "intent",
        "flow_intent": spec.intent,
        "params": params,
        "awaiting": None,
        "candidates": [],
        "question": None,
        "missing": [],
        "confirm_token": None,  # 新发起（或改了参数）的操作，旧的确认不再沿用
        "customer_id": None,
        "product_id": None,
    }
    if continuing:
        # 客户、产品名没变就沿用上一轮已解析的编号
        if not args.get("customer_name") or args["customer_name"] == saved.get("params", {}).get("customer_name"):
            update["customer_id"] = saved.get("customer_id")
        if not args.get("product_name") or args["product_name"] == saved.get("params", {}).get("product_name"):
            update["product_id"] = saved.get("product_id")
    return update


def route_after_extract(state: OperatorState) -> str:
    return {"confirm": "confirm", "cancel": "cancel", "unknown": "clarify"}.get(state["route"], "authorize")


# ---------------------------------------------------------------------------
# 意图级授权（角色 + Agent 能力上限）；对象级在实体解析和业务服务里
# ---------------------------------------------------------------------------
async def authorize_intent(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = _ctx(runtime)
    spec = _spec(state)
    try:
        await authorize(ctx.principal, spec.permission, None, via_agent=_agent_name(runtime), db=ctx.db)
    except ForbiddenError as exc:
        return _reject(exc.code, prompts.REJECTED_TEXT.format(reason=prompts.ROLE_DENIED.format(intent=spec.intent)))
    return {"outcome": "next"}


# ---------------------------------------------------------------------------
# 实体解析
# ---------------------------------------------------------------------------
async def resolve_customer(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = _ctx(runtime)
    agent = _agent_name(runtime)
    spec = _spec(state)
    name = (state.get("params") or {}).get("customer_name")
    # 可疑上报（needs_customer=False）之类：参数里有 customer_name 仍需解析成 customer_id；
    # 没带姓名且不强制需要客户时才直接跳过
    if state.get("customer_id") or (not spec.needs_customer and not name):
        return {"outcome": "next"}
    if not name:
        target = ctx.request.customer_id  # 前端选定的客户
        if target is not None:
            if not await _in_scope(ctx, spec, target, agent):
                return _reject(403, prompts.REJECTED_TEXT.format(reason=prompts.REQUEST_CUSTOMER_OUT_OF_SCOPE))
            return {"outcome": "next", "customer_id": target}
        if not spec.needs_customer:
            return {"outcome": "next"}
        return _ask(prompts.ASK_CUSTOMER.format(intent=spec.intent), ["customer_name"])

    start = time.perf_counter()
    rows = (
        await ctx.db.execute(
            select(SysUser.id, SysUser.real_name, SysUser.phone)
            .where(SysUser.user_type == "CUSTOMER", SysUser.real_name == name)
            .order_by(SysUser.id)
            .limit(SAME_NAME_LIMIT)
        )
    ).all()
    allowed = [r for r in rows if await _in_scope(ctx, spec, int(r.id), agent)]
    _record(ctx, "resolve_customer", "success", start)
    if not rows:
        return _ask(prompts.CUSTOMER_NOT_FOUND.format(name=mask_name(name)), ["customer_name"])
    if not allowed:
        return _reject(403, prompts.REJECTED_TEXT.format(reason=prompts.CUSTOMER_OUT_OF_SCOPE.format(name=mask_name(name))))
    if len(allowed) == 1:
        return {"outcome": "next", "customer_id": int(allowed[0].id)}
    candidates = [
        {
            "index": i,
            "customer_id": int(r.id),
            "name": mask_name(r.real_name),
            "phone_tail": phone_tail(r.phone) if r.phone else "",
        }
        for i, r in enumerate(allowed[:CANDIDATE_LIMIT], 1)
    ]
    return {"outcome": "disambiguate", "candidates": candidates}


async def resolve_product(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = _ctx(runtime)
    spec = _spec(state)
    if not spec.needs_product or state.get("product_id"):
        return {"outcome": "next"}
    name = (state.get("params") or {}).get("product_name")
    if not name:
        return _ask(prompts.ASK_PRODUCT.format(verb=spec.verb or spec.intent), ["product_name"])
    start = time.perf_counter()
    rows, _total = await ProductService(ctx.db).list_products(offset=0, limit=PRODUCT_LOOKUP_LIMIT, keyword=name)
    _record(ctx, "ProductService.list_products", "success", start)
    exact = [p for p in rows if name in (p.product_name, p.product_code)]
    if len(exact) == 1:
        return {"outcome": "next", "product_id": exact[0].id}
    if not rows:
        return _ask(prompts.PRODUCT_NOT_FOUND.format(name=name), ["product_name"])
    if len(rows) == 1:
        return {"outcome": "next", "product_id": rows[0].id}
    candidates = [
        {
            "index": i,
            "product_id": p.id,
            "product_code": p.product_code,
            "product_name": p.product_name,
            "risk_level": p.risk_level,
            "status": p.status,
        }
        for i, p in enumerate((exact or rows)[:CANDIDATE_LIMIT], 1)
    ]
    return {"outcome": "choose", "candidates": candidates}


async def check_params(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    gap = missing_fields(_spec(state), state.get("params") or {})
    if gap is not None:
        fields, question = gap
        return _ask(question, list(fields))
    return {"outcome": "next"}


# ---------------------------------------------------------------------------
# 执行：调用业务服务
# ---------------------------------------------------------------------------
def _order_service(ctx: AgentContext, agent: str) -> OrderService:
    return OrderService(ctx.db, store=_confirm_store(ctx), via_agent=agent)


def _accepted_reply(spec: IntentSpec, result: dict[str, Any]) -> str:
    parts = [spec.intent]
    if result.get("transaction_no"):
        parts.append(f"流水号 {result['transaction_no']}")
    if result.get("work_order_no"):
        parts.append(f"工单号 {result['work_order_no']}")
    return prompts.ACCEPTED_TEXT.format(what="：" + "，".join(parts))


def _submit_outcome(res: PendingConfirmResult | AcceptedResult, spec: IntentSpec) -> dict[str, Any]:
    if isinstance(res, PendingConfirmResult):
        pc = res.pending_confirm
        return {"outcome": "pending", "pending_confirm": pc.model_dump(), "confirm_token": pc.confirm_token}
    result = res.model_dump()
    return {"outcome": "accepted", "op_result": result, "reply": _accepted_reply(spec, result)}


async def execute(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = _ctx(runtime)
    agent = _agent_name(runtime)
    spec = _spec(state)
    start = time.perf_counter()
    try:
        out = await _EXECUTORS[spec.tool](state, ctx, spec, agent)
    except AppError as exc:
        _record(ctx, f"execute.{spec.tool}", "error", start)
        return _reject_from(exc)
    _record(ctx, f"execute.{spec.tool}", "success", start)
    return out


async def _submit(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str, op: Any) -> dict[str, Any]:
    sid = ctx.request.session_id
    res = await _order_service(ctx, agent).submit(
        ctx.principal, op, idempotency_key=idempotency_key(sid, ctx.turn_no), session_id=sid
    )
    return _submit_outcome(res, spec)


async def _exec_purchase(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    p = state.get("params") or {}
    op = PurchaseOp(customer_id=int(state["customer_id"]), product_id=int(state["product_id"]), amount=p["amount"])  # type: ignore[arg-type]
    return await _submit(state, ctx, spec, agent, op)


async def _exec_redeem(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    p = state.get("params") or {}
    op = RedeemOp(customer_id=int(state["customer_id"]), product_id=int(state["product_id"]), shares=p["shares"])  # type: ignore[arg-type]
    return await _submit(state, ctx, spec, agent, op)


async def _exec_transfer(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    p = state.get("params") or {}
    op = TransferOp(
        customer_id=int(state["customer_id"]),  # type: ignore[arg-type]
        amount=p["amount"],
        counterparty_account=p["counterparty_account"],
        counterparty_name=p["counterparty_name"],
        counterparty_region=p.get("counterparty_region"),
    )
    return await _submit(state, ctx, spec, agent, op)


async def _exec_contact(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    p = state.get("params") or {}
    op = ContactOp(
        customer_id=int(state["customer_id"]),  # type: ignore[arg-type]
        phone=p.get("phone"),
        email=p.get("email"),
        address=p.get("address"),
    )
    res = await _order_service(ctx, agent).update_contact(ctx.principal, op)
    result = res.model_dump()
    return {"outcome": "accepted", "op_result": result, "reply": _accepted_reply(spec, result)}


async def _exec_work_order(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    p = state.get("params") or {}
    order_type, fixed_sub = WORK_ORDER_TYPES[spec.intent]
    sub_type = fixed_sub if fixed_sub is not None else p.get("sub_type")
    customer_id = int(state["customer_id"])  # type: ignore[arg-type]
    # 与 POST /api/workorder 相同：先按工单类型的权限码做对象级授权，再创建
    await authorize(ctx.principal, spec.permission, CustomerResource(customer_id), via_agent=agent, db=ctx.db)
    order = await workorder_svc.create_work_order(
        ctx.db,
        ctx.principal,
        order_type=order_type,
        sub_type=sub_type,
        customer_id=customer_id,
        priority=p.get("priority") or "普通",
        biz_content={"description": p["description"], "source": "业务操作对话"} if p.get("description") else None,
    )
    result = {
        "id": order.id,
        "work_order_no": order.work_order_no,
        "order_type": order.order_type,
        "sub_type": order.sub_type,
        "status": order.status,
    }
    reply = prompts.ACCEPTED_TEXT.format(what=f"：{order_type}工单，工单号 {order.work_order_no}")
    return {"outcome": "accepted", "op_result": result, "reply": reply}


async def _exec_product_query(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    p = state.get("params") or {}
    rows, total = await ProductService(ctx.db).list_products(
        offset=0,
        limit=PRODUCT_QUERY_LIMIT,
        product_type=p.get("product_type"),
        risk_level=p.get("risk_level"),
        status=p.get("status"),
        keyword=p.get("keyword"),
    )
    products = [
        {
            "product_id": x.id,
            "product_code": x.product_code,
            "product_name": x.product_name,
            "product_type": x.product_type,
            "risk_level": x.risk_level,
            "expected_return": None if x.expected_return is None else str(x.expected_return),
            "min_amount": str(x.min_amount),
            "nav": None if x.nav is None else str(x.nav),
            "status": x.status,
        }
        for x in rows
    ]
    reply = prompts.PRODUCT_QUERY_TEXT.format(total=total, n=len(products)) if products else prompts.PRODUCT_QUERY_EMPTY
    return {"outcome": "accepted", "op_result": {"total": total, "products": products}, "reply": reply}


async def _exec_workorder_query(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    """工单查询（2026-12-08 新增意图）：只读，直接调工单服务的列表查询，可见范围由服务按角色定
    （顾问、经理看名下客户的工单和指派给自己的；风控专员只看可疑交易上报；管理员看全部）。
    用户没有指定状态时默认查未结工单（待处理、处理中、待审核），即"待办"。"""
    p = state.get("params") or {}
    items, total = await workorder_svc.list_work_orders(
        ctx.db,
        ctx.principal,
        status=p.get("status"),
        statuses=None if p.get("status") else ("待处理", "处理中", "待审核"),
        order_type=p.get("order_type"),
        offset=0,
        limit=WORKORDER_QUERY_LIMIT,
    )
    orders = items

    shown = [
        {
            "work_order_no": o["work_order_no"],
            "order_type": o["order_type"],
            "sub_type": o["sub_type"],
            "customer_name": o["customer_name"],
            "status": o["status"],
            "current_node": o["current_node"],
            "priority": o["priority"],
            "create_time": o["create_time"],
        }
        for o in orders
    ]
    if not orders:
        reply = prompts.WORKORDER_QUERY_EMPTY if not p.get("status") else prompts.WORKORDER_QUERY_EMPTY_FILTERED.format(status=p["status"])
        return {"outcome": "accepted", "op_result": {"total": 0, "orders": []}, "reply": reply}
    lines = ["| 工单号 | 类型 | 客户 | 状态 | 优先级 | 创建时间 |", "| --- | --- | --- | --- | --- | --- |"]
    for o in shown:
        when = (o["create_time"] or "")[:16].replace("T", " ")
        # 编号里的 14 位时间戳串会被归档脱敏（mask_text 掩长数字串，已知遗留"长编号被掩码"）；
        # 表格只显后缀 8 位避免输出被掩成星号，完整编号在结构化 orders 里
        lines.append(
            f"| WO…{o['work_order_no'][-8:]} | {o['order_type']}{('/' + o['sub_type']) if o['sub_type'] else ''}"
            f" | {o['customer_name'] or '-'} | {o['status']}（{o['current_node']}） | {o['priority']} | {when} |"
        )
    scope = prompts.WORKORDER_QUERY_OPEN if not p.get("status") else prompts.WORKORDER_QUERY_FILTERED.format(status=p["status"])
    reply = prompts.WORKORDER_QUERY_TEXT.format(scope=scope, total=total, n=len(shown)) + "\n\n" + "\n".join(lines)
    return {"outcome": "accepted", "op_result": {"total": total, "orders": shown}, "reply": reply}


async def _exec_customer_query(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    """仅查询已授权的客户；对象级授权在每次执行前再次核验。"""
    customer_id = int(state["customer_id"])
    await authorize(ctx.principal, spec.permission, CustomerResource(customer_id), via_agent=agent, db=ctx.db)
    if spec.tool == "query_customer":
        from app.service.profile import get_profile_cached

        data = await get_profile_cached(ctx.db, customer_id, include_staff_fields=False)
        result = {key: data.get(key) for key in ("customer_id", "customer_level", "risk_level", "risk_level_code")}
        result["real_name"] = mask_name(data.get("real_name") or "")
        return {"outcome": "accepted", "op_result": result, "reply": f"客户 {result['real_name']} 的资料已查询。"}
    if spec.tool == "query_holdings":
        rows = (await ctx.db.execute(
            select(FinHoldings, FinProduct).outerjoin(FinProduct, FinProduct.id == FinHoldings.product_id)
            .where(FinHoldings.customer_id == customer_id, FinHoldings.status == "持有中")
            .order_by(FinHoldings.id).limit(50)
        )).all()
        items = [{"product_name": p.product_name if p else None, "shares": str(h.shares),
                  "current_value": str(h.current_value)} for h, p in rows]
        lines = [f"- {item['product_name'] or '未知产品'}：{item['shares']} 份，市值 {item['current_value']} 元" for item in items]
        return {"outcome": "accepted", "op_result": {"holdings": items},
                "reply": f"查询到 {len(items)} 条持仓。" + ("\n\n" + "\n".join(lines) if lines else "")}
    rows = (await ctx.db.execute(
        select(FinTransaction, FinProduct).outerjoin(FinProduct, FinProduct.id == FinTransaction.product_id)
        .where(FinTransaction.customer_id == customer_id)
        .order_by(FinTransaction.trade_time.desc(), FinTransaction.id.desc()).limit(10)
    )).all()
    items = [{"transaction_no": t.transaction_no, "transaction_type": t.transaction_type,
              "product_name": p.product_name if p else None, "amount": str(t.amount) if t.amount is not None else None,
              "status": t.status, "trade_time": t.trade_time.isoformat() if t.trade_time else None} for t, p in rows]
    lines = [f"- {item['transaction_type']}：{item['amount'] or '—'} 元，{item['status']}" for item in items]
    return {"outcome": "accepted", "op_result": {"transactions": items},
            "reply": f"查询到最近 {len(items)} 笔交易。" + ("\n\n" + "\n".join(lines) if lines else "")}


async def _exec_suspicious(state: OperatorState, ctx: AgentContext, spec: IntentSpec, agent: str) -> dict[str, Any]:
    """可疑上报（D7）：调用预警服务的 report。授权已在子图 authorize 节点按 alert.report 判过角色与能力上限，
    这里再做对象级判定后报送；预警未确认、不存在或已报送时按业务异常转成 rejected。

    两种形态（验收修复 2026-12-09，需求 5.11"上报客户A的可疑交易"）：
    - 带 alert_id：报送既有已确认预警（模拟报送）。
    - 不带 alert_id、给了客户：人工上报该客户的可疑交易，生成"可疑意图"预警 + 可疑交易上报工单（进入待核查队列）。
    """
    from app.service import alert as alert_svc

    ref = str((state.get("params") or {}).get("alert_id", "")).strip()
    if not ref:
        customer_id = state.get("customer_id")
        if customer_id is None:
            raise BadRequestError("请提供预警编号，或指明要上报可疑交易的客户")
        reason = str((state.get("params") or {}).get("reason") or "").strip() or "人工上报可疑交易"
        await authorize(ctx.principal, spec.permission, CustomerResource(int(customer_id)), via_agent=agent, db=ctx.db)
        engine = RiskEngine(ctx.db)
        alert, order = await engine.report_manual_suspicion(
            int(customer_id), reason, reporter_id=ctx.principal.user_id, session_id=ctx.request.session_id
        )
        result = {
            "alert_no": alert.alert_no,
            "work_order_no": order.work_order_no,
            "customer_id": int(customer_id),
            "status": order.status,
        }
        reply = (
            f"已受理可疑上报：生成待核查线索 {alert.alert_no} 与可疑交易上报工单 {order.work_order_no}（待处理）。"
            "报送细节仅内网风控与合规岗位可见。"
        )
        return {"outcome": "accepted", "op_result": result, "reply": reply}
    alert = await alert_svc.find_alert(ctx.db, ref)
    if alert is None:
        raise NotFoundError("没有找到这条预警")
    await authorize(ctx.principal, spec.permission, CustomerResource(alert.customer_id), via_agent=agent, db=ctx.db)
    result = await alert_svc.handle_alert(ctx.db, ctx.principal, alert_id=alert.id, action="report")
    # 话术写在本函数里（本轮只改 _exec_suspicious，不动 prompts）：报送一律注明"模拟"（OQ-17）
    reply = f"预警 {result['alert_no']} 已完成模拟报送（演示系统不对接监管）。"
    return {"outcome": "accepted", "op_result": result, "reply": reply}


_EXECUTORS = {
    "purchase": _exec_purchase,
    "redeem": _exec_redeem,
    "transfer": _exec_transfer,
    "update_contact": _exec_contact,
    "reassess_risk": _exec_work_order,
    "create_workorder": _exec_work_order,
    "query_product": _exec_product_query,
    "query_workorder": _exec_workorder_query,
    "query_customer": _exec_customer_query,
    "query_holdings": _exec_customer_query,
    "query_transactions": _exec_customer_query,
    "report_suspicious": _exec_suspicious,
}


# ---------------------------------------------------------------------------
# 二次确认（对话入口，API 第五节）
# ---------------------------------------------------------------------------
async def confirm(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """说"确认"或带 confirm_token：本会话最新令牌 → 核对是本流程正在等确认的那一笔 → 会话归属 → OrderService.confirm。

    - 沉默不会走到这里；超时由 Redis TTL 让令牌消失，OrderService 报"确认已失效"；
    - 换人确认由 OrderService 拒绝（只有原经办人能确认）；别的会话里取不到这个会话的令牌；
    - 同会话发起新操作后：新令牌替换旧令牌（ConfirmStore），本流程的状态也换成新的一笔，旧令牌对不上。
    """
    ctx = _ctx(runtime)
    agent = _agent_name(runtime)
    sid = ctx.request.session_id
    requested = ctx.request.confirm_token
    ours = state.get("confirm_token") if state.get("awaiting") == "confirm" else None
    if ours is None and requested is None:
        return {"outcome": "none"}

    latest = await _confirm_store(ctx).latest_token(sid)
    if latest is None or ours != latest or (requested is not None and requested != latest):
        return _reject(400, prompts.CONFIRM_EXPIRED)

    meta = await _memory(ctx).get_meta(sid)
    if meta.owner != ctx.principal.user_id:
        return _reject(403, prompts.REJECTED_TEXT.format(reason="会话不属于当前用户"))

    start = time.perf_counter()
    try:
        res = await _order_service(ctx, agent).confirm(ctx.principal, latest)
    except AppError as exc:
        _record(ctx, "OrderService.confirm", "error", start)
        if exc.message == EXPIRED_MESSAGE:
            return _reject(exc.code, prompts.CONFIRM_EXPIRED)
        return _reject_from(exc)
    _record(ctx, "OrderService.confirm", "success", start)
    result = res.model_dump()
    return {"outcome": "accepted", "op_result": result, "reply": _accepted_reply(_spec(state), result)}


def route_after_confirm(state: OperatorState) -> str:
    return {"accepted": "accepted", "reject": "reject"}.get(state["outcome"], "no_pending")


# ---------------------------------------------------------------------------
# 输出节点
# ---------------------------------------------------------------------------
def _customer_options(candidates: list[dict[str, Any]]) -> str:
    return "；".join(
        f"{c['index']}. {c['name']}（尾号 {c['phone_tail']}）" if c.get("phone_tail") else f"{c['index']}. {c['name']}（无手机号）"
        for c in candidates
    )


def _product_options(candidates: list[dict[str, Any]]) -> str:
    return "；".join(f"{c['index']}. {c['product_name']}（{c['product_code']}，{c['risk_level']}）" for c in candidates)


async def ask_more_info(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    return {
        "status": "need_more_info",
        "reply": state.get("question") or prompts.UNKNOWN_TEXT,
        "awaiting": "slot",
        "candidates": [],
        "persist": "save",
    }


async def disambiguate_customer(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    candidates = state.get("candidates") or []
    reply = prompts.DISAMBIGUATE_CUSTOMER.format(n=len(candidates), options=_customer_options(candidates))
    return {"status": "need_disambiguation", "reply": reply, "awaiting": "customer", "question": reply, "persist": "save"}


async def choose_product(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    candidates = state.get("candidates") or []
    reply = prompts.CHOOSE_PRODUCT.format(n=len(candidates), options=_product_options(candidates))
    return {"status": "need_disambiguation", "reply": reply, "awaiting": "product", "question": reply, "persist": "save"}


async def await_confirm(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    pc = state.get("pending_confirm") or {}
    minutes = max(1, get_operation_config().confirm_ttl_seconds // 60)
    return {
        "status": "pending_confirm",
        "reply": prompts.PENDING_CONFIRM_TEXT.format(summary=pc.get("summary", ""), minutes=minutes),
        "awaiting": "confirm",
        "candidates": [],
        "question": None,
        "persist": "save",
    }


async def accepted(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    return {"status": "accepted", "persist": "clear"}


async def reject(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    # 被拒即结束本次办理：跨轮状态清空，要办就重新发起
    return {"status": "rejected", "reply": state.get("reply") or prompts.REJECTED_TEXT.format(reason="不允许执行该操作"), "persist": "clear"}


async def clarify(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """认不出要办什么：正在等用户选择或补充时原样再问，跨轮状态保持；否则列出可办理的业务。"""
    awaiting = state.get("awaiting")
    candidates = state.get("candidates") or []
    if awaiting == "customer" and candidates:
        reply = prompts.SELECTION_RETRY.format(hint="手机尾号") + _customer_options(candidates)
        return {"status": "need_disambiguation", "reply": reply, "persist": "keep"}
    if awaiting == "product" and candidates:
        reply = prompts.SELECTION_RETRY.format(hint="产品代码") + _product_options(candidates)
        return {"status": "need_disambiguation", "reply": reply, "persist": "keep"}
    if awaiting == "slot" and state.get("question"):
        return {"status": "need_more_info", "reply": state["question"], "persist": "keep"}
    return {"status": "need_more_info", "reply": prompts.UNKNOWN_TEXT, "persist": "keep"}


async def no_pending(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    return {"status": "need_more_info", "reply": prompts.NO_PENDING_CONFIRM, "persist": "keep"}


async def cancel(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """说"取消"（2026-12-06 补）：作废本流程正在等确认的令牌和本会话最新令牌（只作废本人经办的），清空跨轮状态。

    作废走 ConfirmStore.revoke，与确认一样先比对经办人；作废之后再说"确认"或点旧按钮都不会执行。
    """
    ctx = _ctx(runtime)
    store = _confirm_store(ctx)
    tokens = {state.get("confirm_token"), await store.latest_token(ctx.request.session_id)} - {None}
    for token in tokens:
        await store.revoke(token, ctx.principal.user_id)
    had_flow = bool(state.get("flow_intent") and state.get("awaiting")) or bool(tokens)
    return {
        "status": "need_more_info",
        "reply": prompts.CANCELLED_TEXT if had_flow else prompts.NOTHING_TO_CANCEL,
        "candidates": [],
        "persist": "clear",
    }


async def finish(state: OperatorState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """写回跨轮状态（Redis），产出骨架要的 state["result"]。"""
    ctx = _ctx(runtime)
    sid = ctx.request.session_id
    store = FlowStore(_memory(ctx))
    persist = state.get("persist", "keep")
    if persist == "save":
        await store.save(sid, ctx.principal.user_id, dict(state))
    elif persist == "clear":
        await store.clear(sid)

    status = state.get("status") or "need_more_info"
    spec = SPEC_BY_INTENT.get(state.get("flow_intent") or "")
    if state.get("route") == "confirm":
        action: str | None = CONFIRM_ACTION
    elif state.get("route") == "cancel":
        action, spec = None, None  # 取消不对应任何业务接口，也不再回显参数
    else:
        action = spec.action if spec else None
    extras = {
        "action": action,
        "params": masked_params(state) if spec else {},
        "status": status,
        "pending_confirm": state.get("pending_confirm") if status == "pending_confirm" else None,
        "result": state.get("op_result") if status == "accepted" else None,
        "candidates": (state.get("candidates") or []) if status == "need_disambiguation" else [],
        "code": state.get("code") if status == "rejected" else None,
    }
    return {"result": HandlerResult(text=state.get("reply") or "", extras=extras)}
