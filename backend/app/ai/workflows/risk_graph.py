"""风控 Agent 的处理子图（OQ-39，架构 3.2、4.5，FR-605）。

挂在骨架图的 handle 处（RiskAgent.build_handler_graph）。进来时意图分类、低置信追问、授权都已由骨架完成：
查预警要求 alert.view、处置预警要求 alert.handle、可疑上报要求 alert.report——管理员能进风控对话
（chat.risk），但角色没有处置权限，骨架的授权节点就直接 403，到不了这里（API 2.2 末注）。
节点与条件边：

    START ─┬─ 查预警 → query ──→ END（alerts：列表或详情）
           ├─ 处置预警 → handle ─→ END（handled：处置结果；缺编号、缺结论 → 追问）
           ├─ 可疑上报 → report ─→ END（handled：报送结果；缺编号 → 追问）
           └─ 其他 → reject（ForbiddenError，失败即关闭）

- query：alert_id 给了查详情，否则按 intent.data 里的 level/status/source/customer_id/日期筛选查列表（第一页 20 条）。
  业务异常（编号不存在）转成简短回复，不假装查到。
- handle / report：没给预警编号就追问（任务说明的硬性要求）；confirm/dismiss 缺结论再追问结论。
  编号支持 ALT 开头或数字 ID（service.alert.find_alert）。对象级授权在调用服务前过 authorize + CustomerResource。
- 状态判断只在 service/alert.py，图里不另写；服务抛的 400/403/404 一律转成 REJECTED_TEXT 回复。
- 回复都是模板拼接（不走 LLM），口径"待核查线索"（OQ-17）；结构化结果放 extras.alerts / extras.handled。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.ai.agents.base import AgentContext, HandlerResult
from app.ai.prompts import risk as prompts
from app.ai.workflows.base_graph import AgentGraphState, AgentRun
from app.core.exceptions import AppError, ForbiddenError
from app.core.security.policy import CustomerResource, authorize
from app.service import alert as alert_svc

logger = logging.getLogger("app.agent.risk")

INTENT_QUERY = "查预警"
INTENT_HANDLE = "处置预警"
INTENT_REPORT = "可疑上报"
LIST_LIMIT = 20  # 对话里一次列出的条数


class RiskState(AgentGraphState, total=False):
    """图状态：节点之间传递的本轮数据。依赖（db、principal 等）在 runtime context 里。"""

    alerts: Any  # 列表 list 或详情 dict
    handled: dict[str, Any]


def _ctx(runtime: Runtime[AgentRun]) -> AgentContext:
    return runtime.context.ctx


def _record(ctx: AgentContext, tool: str, status: str, start: float) -> None:
    ctx.tool_calls.append(
        {"tool": tool, "status": status, "execution_time_ms": int((time.perf_counter() - start) * 1000)}
    )


def _filters(state: RiskState) -> dict[str, Any]:
    """意图分类抽出的筛选条件；空值去掉，customer_id=0 视为没给。"""
    data = state["intent"].data
    out: dict[str, Any] = {}
    for key in ("level", "status", "source", "date_from", "date_to"):
        raw = data.get(key)
        value = raw.strip() if isinstance(raw, str) else raw
        if value:
            out[key] = value
    cid = data.get("customer_id")
    if isinstance(cid, int) and cid > 0:
        out["customer_id"] = cid
    elif isinstance(cid, str) and cid.isdigit():
        out["customer_id"] = int(cid)
    return out


def _action(state: RiskState, intent: str) -> str:
    """处置动作：可疑上报固定 report；处置预警取抽出的 action，没明说按 confirm。"""
    if intent == INTENT_REPORT:
        return "report"
    action = (state["intent"].data.get("action") or "").strip()
    return action if action in ("start", "confirm", "dismiss") else "confirm"


def route_intent(state: RiskState) -> str:
    return {
        INTENT_QUERY: "query",
        INTENT_HANDLE: "handle",
        INTENT_REPORT: "report",
    }.get(state["intent"].name, "reject")


async def reject(state: RiskState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    raise ForbiddenError("不允许执行该操作")  # 认不出的意图在分类一步已低置信追问；到这里一律失败即关闭


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
async def query(state: RiskState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = _ctx(runtime)
    data = state["intent"].data
    ref = (data.get("alert_id") or "").strip()
    start = time.perf_counter()
    try:
        if ref:
            alert = await alert_svc.find_alert(ctx.db, ref)
            if alert is None:
                _record(ctx, "alert.detail", "error", start)
                return {"result": HandlerResult(text=prompts.REJECTED_TEXT.format(reason="没有找到这条预警"))}
            detail = await alert_svc.get_alert_detail(ctx.db, alert.id)
            customer = detail["customer"]["customer_id"]
            if customer is not None:
                await authorize(ctx.principal, "alert.view", CustomerResource(customer), via_agent="risk", db=ctx.db)
            _record(ctx, "alert.detail", "success", start)
            text = prompts.DETAIL_TEXT.format(
                alert_no=detail["alert_no"],
                level=prompts.LEVEL_LABEL.get(detail["alert_level"], detail["alert_level"]),
                status=detail["status"],
                report_status=detail["report_status"],
            )
            return {"result": HandlerResult(text=text, extras={"alerts": detail})}

        filters = _filters(state)
        target = ctx.request.customer_id
        if target is not None:
            filters["customer_id"] = target  # 前端选定的客户优先（入口已对选定客户做过对象级判定）
        items, total = await alert_svc.list_alerts(ctx.db, offset=0, limit=LIST_LIMIT, **filters)
        if filters.get("customer_id"):
            await authorize(
                ctx.principal, "alert.view", CustomerResource(filters["customer_id"]), via_agent="risk", db=ctx.db
            )
        _record(ctx, "alert.list", "success", start)
        text = prompts.LIST_TEXT.format(total=total, n=len(items)) if items else prompts.LIST_EMPTY
        return {"result": HandlerResult(text=text, extras={"alerts": items})}
    except AppError as exc:
        _record(ctx, "alert.query", "error", start)
        text = prompts.REJECTED_TEXT.format(reason=exc.message)
        return {"result": HandlerResult(text=text, extras={"code": exc.code})}


# ---------------------------------------------------------------------------
# 处置与报送
# ---------------------------------------------------------------------------
async def _handle_or_report(state: RiskState, runtime: Runtime[AgentRun], intent: str) -> dict[str, Any]:
    ctx = _ctx(runtime)
    data = state["intent"].data
    ref = (data.get("alert_id") or "").strip()
    action = _action(state, intent)

    if not ref:
        ask = prompts.ASK_ALERT_ID_REPORT if action == "report" else prompts.ASK_ALERT_ID
        return {"result": HandlerResult(text=ask)}
    handle_result = (data.get("handle_result") or "").strip() or None
    if action in ("confirm", "dismiss") and not handle_result:
        return {"result": HandlerResult(text=prompts.ASK_HANDLE_RESULT)}

    alert = await alert_svc.find_alert(ctx.db, ref)
    if alert is None:
        return {"result": HandlerResult(text=prompts.REJECTED_TEXT.format(reason="没有找到这条预警"))}

    permission = "alert.report" if action == "report" else "alert.handle"
    start = time.perf_counter()
    try:
        await authorize(ctx.principal, permission, CustomerResource(alert.customer_id), via_agent="risk", db=ctx.db)
        result = await alert_svc.handle_alert(
            ctx.db, ctx.principal, alert_id=alert.id, action=action, handle_result=handle_result
        )
    except AppError as exc:
        _record(ctx, f"alert.{action}", "error", start)
        logger.info("风控对话处置被拒: action=%s ref=%s code=%s", action, ref, exc.code)
        return {
            "result": HandlerResult(text=prompts.REJECTED_TEXT.format(reason=exc.message), extras={"code": exc.code})
        }
    _record(ctx, f"alert.{action}", "success", start)
    table = prompts.ACTION_TEXTS if result["work_order_no"] else prompts.ACTION_TEXTS_NO_ORDER
    text = table[action].format(alert_no=result["alert_no"])
    return {"result": HandlerResult(text=text, extras={"handled": result})}


async def handle(state: RiskState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    return await _handle_or_report(state, runtime, INTENT_HANDLE)


async def report(state: RiskState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    return await _handle_or_report(state, runtime, INTENT_REPORT)


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------
def build_risk_graph() -> StateGraph:
    """未编译的子图，由骨架编译并挂到 handle 节点。"""
    g = StateGraph(RiskState, context_schema=AgentRun)
    g.add_node("reject", reject)
    g.add_node("query", query)
    g.add_node("handle", handle)
    g.add_node("report", report)
    g.add_conditional_edges(
        START, route_intent, {"query": "query", "handle": "handle", "report": "report", "reject": "reject"}
    )
    for terminal in ("reject", "query", "handle", "report"):
        g.add_edge(terminal, END)
    return g
