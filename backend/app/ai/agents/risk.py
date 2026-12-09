"""风控 Agent（FR-605，架构 3.2、4.5，OQ-39）：第 5 个 Agent，查预警、处置预警、可疑上报。

接进骨架的方式：

- classify_intent：CLASSIFY_PROMPT | ctx.llm.chat_model(json_mode=True)，把自然语言抽成结构化指令
  （动作、预警编号、筛选条件、处置结论），原样放进 IntentResult.data 交给子图。解析失败按低置信处理，骨架追问。
- 骨架的授权节点按意图要求权限码：查预警 alert.view、处置预警 alert.handle、可疑上报 alert.report。
  管理员有 chat.risk 能进对话，但角色没有处置、报送权限，在授权节点自然被拒（403），到不了子图。
- build_handler_graph：子图（app/ai/workflows/risk_graph.py）替换骨架的处理节点，get_handler 不再被调用。

响应在公共字段之外带 alerts（查询结果：列表或详情）或 handled（处置结果），业务被拒时带 code。
能力上限：chat.risk、alert.view、alert.handle、alert.report。业务操作 Agent 的"可疑上报"也走 alert.report，
两个 Agent 的能力上限都含它，互不影响（能力上限与角色权限取交集，最后都是只有风控专员能过）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar

from langchain_core.output_parsers import JsonOutputParser

from app.ai.agents.base import AgentBase, AgentContext, Handler, IntentResult, history_as_messages
from app.ai.agents.registry import register_agent
from app.ai.prompts import risk as prompts
from app.ai.workflows.risk_graph import INTENT_HANDLE, INTENT_KNOWLEDGE, INTENT_QUERY, INTENT_REPORT, build_risk_graph
from app.core.exceptions import ForbiddenError

if TYPE_CHECKING:
    from langgraph.graph import StateGraph

logger = logging.getLogger("app.agent.risk")

FALLBACK_TEXT = "抱歉，风控服务暂时不可用，请稍后重试。未执行任何处置。"
OTHER_INTENT = "其他"
ALL_LABELS = (INTENT_QUERY, INTENT_HANDLE, INTENT_REPORT, INTENT_KNOWLEDGE, OTHER_INTENT)
HISTORY_MESSAGES = 4

# 意图 → 授权项：查预警只读（风、管都有）；处置、报送只有风控专员
_PERMISSION_BY_INTENT = {
    INTENT_QUERY: "alert.view",
    INTENT_HANDLE: "alert.handle",
    INTENT_REPORT: "alert.report",
    INTENT_KNOWLEDGE: "alert.view",
}


@register_agent
class RiskAgent(AgentBase):
    name: ClassVar[str] = "risk"
    label: ClassVar[str] = "风控"
    entry_permission: ClassVar[str] = "chat.risk"
    capabilities: ClassVar[frozenset[str]] = frozenset({"chat.risk", "alert.view", "alert.handle", "alert.report"})
    fallback_text: ClassVar[str] = FALLBACK_TEXT
    clarify_default_text: ClassVar[str] = (
        "我不太确定您的意思。您可以查询预警（按级别、状态、客户或编号）、处置预警、对已确认预警做模拟报送，"
        "或咨询预警分级、规则口径与合规要求，请具体说明。"
    )

    # -- 钩子 -------------------------------------------------------------------
    def _scenario_name(self) -> str:
        return "risk_control"

    def required_permission(self, intent: str) -> str:
        return _PERMISSION_BY_INTENT.get(intent, "chat.unknown")  # 不认识的意图：失败即关闭

    @classmethod
    def build_handler_graph(cls) -> StateGraph:
        return build_risk_graph()

    def get_handler(self, intent: str) -> Handler:  # pragma: no cover - 挂了子图后骨架不会调用
        raise ForbiddenError("不允许执行该操作")

    # -- 意图分类 ----------------------------------------------------------------
    async def classify_intent(self, ctx: AgentContext) -> IntentResult:
        model = ctx.llm.chat_model(masker=ctx.masker, json_mode=True)
        inputs = {"history": history_as_messages(ctx.history, HISTORY_MESSAGES), "question": ctx.message}
        try:
            msg = await (prompts.CLASSIFY_PROMPT | model).ainvoke(inputs)
            if msg.response_metadata.get("used_backup"):
                ctx.add_degraded("llm_backup")
            data = JsonOutputParser().invoke(msg)
            if not isinstance(data, dict):
                raise ValueError("LLM 返回的不是 JSON 对象")
        except ValueError:
            logger.warning("风控意图分类输出无法解析为 JSON")
            return IntentResult(name="未知", confidence=0.0)
        name = str(data.get("intent", "")).strip()
        try:
            confidence = max(0.0, min(1.0, float(data.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0.0
        clarify = (data.get("clarify_question") or "").strip() or None
        if name not in ALL_LABELS or name == OTHER_INTENT:
            return IntentResult(name="未知", confidence=0.0, clarify_question=clarify)
        return IntentResult(name=name, confidence=confidence, clarify_question=clarify, data=_extract(data))


def _extract(data: dict) -> dict:
    """分类 JSON 里图要用的字段；字符串统一去空白，customer_id 原样保留（0 视为没给）。"""
    out = {}
    for key in ("alert_id", "action", "handle_result", "level", "status", "source", "date_from", "date_to"):
        value = data.get(key)
        out[key] = value.strip() if isinstance(value, str) else (value or "")
    out["customer_id"] = data.get("customer_id") or 0
    return out
