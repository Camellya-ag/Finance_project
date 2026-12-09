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
INTENT_KNOWLEDGE = "规则问答"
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
        INTENT_KNOWLEDGE: "knowledge",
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
# 规则问答（验收修复 2026-12-09）：制度知识 + 本系统规则台账，LLM 只组织语言
# ---------------------------------------------------------------------------
_RULE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 用户说法 → 相关的 RW 规则编号（用于"某种交易命中哪些规则"的候选筛选）
    ("拆分", ("RW-009", "RW-015")),
    ("化整为零", ("RW-009", "RW-015")),
    ("频繁", ("RW-002",)),
    ("快进快出", ("RW-003",)),
    ("大额", ("RW-001", "RW-006", "RW-008")),
    ("现金", ("RW-001",)),
    ("境外", ("RW-011", "RW-013", "RW-020")),
    ("洗钱", ("RW-003", "RW-004", "RW-005")),
)


def _rule_params_text(params: dict[str, Any]) -> str:
    labels = {
        "daily_cash_min": "自然日现金合计阈值",
        "window_days": "时间窗口（天）",
        "min_count": "最少笔数",
        "min_total": "合计金额阈值",
        "window_hours": "时间窗口（小时）",
        "out_ratio": "转出占入账比例",
        "min_out": "转出金额阈值",
        "min_sources": "不同来源账户数",
        "concentration": "集中度比例",
        "inflow_min": "单笔转入阈值",
        "spread_hours": "分散转出窗口（小时）",
        "min_targets": "不同目标账户数",
        "income_multiple": "与申报年收入倍数",
        "daily_min": "当日交易额下限",
        "open_window_days": "开销户统计窗口（天）",
        "open_count": "开户次数阈值",
        "close_within_days": "销户窗口（天）",
        "close_count": "销户数阈值",
    }
    parts = []
    for key, value in params.items():
        parts.append(f"{labels.get(key, key)}={value}")
    return "、".join(parts)


def _rulebook_text(question: str) -> str:
    """本系统规则台账：全量概要 + 与问题相关的规则参数明细。配置是唯一事实来源（risk_rules.yaml）。"""
    from app.rules.config import get_rules_config

    cfg = get_rules_config()
    hit_ids: list[str] = []
    for keyword, ids in _RULE_KEYWORDS:
        if keyword in question:
            hit_ids.extend(ids)
    # 问题里点名编号的优先列出
    import re as _re

    for match in _re.findall(r"RW-?\d{1,3}|R0?\d{1,2}(?!\d)", question, flags=_re.IGNORECASE):
        digits = _re.sub(r"\D", "", match).zfill(3)
        candidate = f"RW-{digits}"
        if candidate in cfg.rules and candidate not in hit_ids:
            hit_ids.insert(0, candidate)

    grading = cfg.grading
    lines = [
        f"规则版本：{cfg.rule_version}，共 {len(cfg.rules)} 条规则（RW-001 至 RW-0{len(cfg.rules):02d}）。",
        "预警分级（OQ-03/OQ-26 就高原则）：按命中条数——1 条且无 30 天同类历史为蓝色（低）；"
        "2–3 条或 1 条加历史为黄色（中）；4 条及以上或 3 条加历史为红色（高）。"
        "按规则自带等级——高风险至少红色，中高风险至少黄色，中低风险至少蓝色。两者取较高。",
        f"置信度按级别固定：蓝 {grading.confidence['blue']}、黄 {grading.confidence['yellow']}、"
        f"红 {grading.confidence['red']}；红色预警触发客户出金挂起并进入合规终审，"
        "初审与合规终审职责分离，同一自然人不得完成两段审核。",
        "可疑交易报送（STR）细节只在内网风控与合规岗位可见，不进入对话、日志或客户页面；"
        "不得向客户透露报送状态、规则命中或证据。",
        "大额交易报告标准：现金类 5 万元，转账类 20 万元。",
    ]
    for rule_id in dict.fromkeys(hit_ids):
        spec = cfg.rules.get(rule_id)
        if spec is None:
            continue
        lines.append(
            f"{spec.rule_id} {spec.name}（风险等级{spec.risk_level}，预警类型{spec.alert_type}）："
            f"{_rule_params_text(spec.params)}"
        )
    if not hit_ids:
        overview = "、".join(f"{spec.rule_id} {spec.name}" for spec in list(cfg.rules.values())[:20])
        lines.append(f"规则清单：{overview}")
    return "\n".join(lines)


async def knowledge(state: RiskState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """规则问答：RAG 检索制度资料（反洗钱手册、销售办法等，员工可见内部资料）+ 规则台账，生成口径回答。"""
    ctx = _ctx(runtime)
    from langchain_core.output_parsers import StrOutputParser

    from app.ai.agents.base import history_as_messages
    from app.ai.rag.retrieval.langchain_retriever import KnowledgeRetriever

    question = ctx.message
    references = ""
    refs: list[dict[str, Any]] = []
    try:
        retriever = KnowledgeRetriever(collection="policy", access_scopes=frozenset({"公开", "内部"}), top_k=4)
        docs, result = await retriever.asearch(question)
        ctx.tool_calls.append(
            {"tool": "rag_search", "status": "success" if docs else "empty",
             "execution_time_ms": result.elapsed_ms if result else 0}
        )
        if docs:
            references = "\n\n".join(
                f"[{i}] 来源《{d.metadata['source']}》 {d.metadata['title']}\n{d.page_content[:600]}"
                for i, d in enumerate(docs, 1)
            )
            refs = [
                {"source": d.metadata["source"], "title": d.metadata["title"], "score": d.metadata.get("score")}
                for d in docs
            ]
        if (not docs) and result is not None and result.degraded:
            for reason in result.degraded:
                ctx.add_degraded(reason)
    except Exception:  # noqa: BLE001 - 检索失败不阻断：台账仍在，降级继续
        logger.warning("风控规则问答检索失败，仅用规则台账回答", exc_info=True)
        ctx.add_degraded("rag")

    # 实时台账：问待处置/待核查数量时补充当前未结预警统计
    live_note = ""
    if any(k in question for k in ("待处置", "待核查", "多少条", "几条", "当前有")):
        open_items, open_total = await alert_svc.list_alerts(ctx.db, offset=0, limit=1, status="未处理")
        live_note = f"\n当前未处理待核查线索共 {open_total} 条（实时台账）。"

    variables = {
        "rulebook": _rulebook_text(question) + live_note,
        "references": references or "（本次检索未命中制度资料，按规则台账作答）",
        "history": history_as_messages(ctx.history, 4),
        "question": question,
    }
    model = ctx.llm.chat_model(masker=ctx.masker)
    try:
        text = await (prompts.KNOWLEDGE_PROMPT | model | StrOutputParser()).ainvoke(variables)
    except AppError:
        raise
    except Exception:  # noqa: BLE001
        logger.warning("风控规则问答生成失败", exc_info=True)
        return {"result": HandlerResult(text=prompts.KNOWLEDGE_FALLBACK_TEXT)}
    return {"result": HandlerResult(text=text.strip(), source_references=refs)}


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
    g.add_node("knowledge", knowledge)
    g.add_conditional_edges(
        START, route_intent,
        {"query": "query", "handle": "handle", "report": "report", "knowledge": "knowledge", "reject": "reject"},
    )
    for terminal in ("reject", "query", "handle", "report", "knowledge"):
        g.add_edge(terminal, END)
    return g
