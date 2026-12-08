"""业务操作 Agent（NL2API，FR-501 至 FR-507，架构 3.2、4.4，OQ-39）。

9 种意图：申购、赎回、转账、信息更新、风评重做、产品查询、工单查询、可疑上报、工单创建（投诉建议）。
接进 AgentBase 骨架的方式：

- classify_intent：从 Redis（session:{id}:meta 的 operator_state）取出上一轮的跨轮状态，判断本轮是二次确认、
  对候选的选择、补参数还是新业务；新业务和补参用 chat_model().bind_tools() 做 Function Calling
  （app/ai/workflows/operator/extract.py）。理解结果放进 IntentResult.data，交给子图。
  Function Calling 没有置信度：认不出时意图记为 clarify、置信度 0，由子图的 clarify 节点追问
  （带 status=need_more_info，并保留正在办理的状态），所以 _intent_threshold 设为 0，不走骨架的追问。
- 骨架的授权一步只核对入口权限 chat.operator（路由层已判过角色）。各意图的业务权限在子图的 authorize 节点
  与业务服务里判定，不允许时返回 status=rejected、code=403，而不是 HTTP 403（API 2.2 status 取值表）。
- build_handler_graph：子图（app/ai/workflows/operator/graph.py）替换骨架的处理节点，get_handler 不再被调用。

响应在公共字段之外带 action、params（已脱敏）、status、pending_confirm、result、candidates、code。
能力上限只含 9 种意图要用的权限码，OrderService 以 via_agent="operator" 授权时据此再核一次。
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, ClassVar

from sqlalchemy import func, select

from app.ai.agents.base import AgentBase, AgentContext, Handler, IntentResult, history_as_messages
from app.ai.agents.registry import register_agent
from app.ai.llm.client import LLMClient
from app.ai.memory.short_term import ShortTermMemory
from app.ai.workflows.operator import build_operator_graph
from app.ai.workflows.operator.extract import HISTORY_MESSAGES, understand
from app.ai.workflows.operator.state import FlowStore
from app.ai.workflows.operator.tools import INTENT_SPECS
from app.model.entities import SysUser
from app.service.confirm_store import ConfirmStore
from app.service.order import get_operation_config

if TYPE_CHECKING:
    from langgraph.graph import StateGraph

logger = logging.getLogger("app.agent.operator")

FALLBACK_TEXT = "抱歉，业务操作服务暂时不可用，请稍后重试。未执行任何操作。"
CUSTOMER_NAME_LOOKUP_LIMIT = 50


@register_agent
class OperatorAgent(AgentBase):
    name: ClassVar[str] = "operator"
    label: ClassVar[str] = "业务操作"
    entry_permission: ClassVar[str] = "chat.operator"
    capabilities: ClassVar[frozenset[str]] = frozenset({"chat.operator", *(s.permission for s in INTENT_SPECS)})
    fallback_text: ClassVar[str] = FALLBACK_TEXT

    def __init__(
        self,
        llm: LLMClient | None = None,
        memory: ShortTermMemory | None = None,
        confirm_store: ConfirmStore | None = None,
    ) -> None:
        super().__init__(llm, memory)
        self._confirm_store = confirm_store

    @property
    def confirm_store(self) -> ConfirmStore:
        if self._confirm_store is None:
            self._confirm_store = ConfirmStore(ttl_seconds=get_operation_config().confirm_ttl_seconds)
        return self._confirm_store

    # -- 钩子 -------------------------------------------------------------------
    def _scenario_name(self) -> str:
        return "business_operation"

    def _intent_threshold(self) -> float:
        return 0.0  # 认不出由子图追问，见模块说明

    def required_permission(self, intent: str) -> str:
        return self.entry_permission  # 各意图的业务权限在子图里判定，拒绝转成 status=rejected

    @classmethod
    def build_handler_graph(cls) -> StateGraph:
        return build_operator_graph()

    def get_handler(self, intent: str) -> Handler:  # pragma: no cover - 挂了子图后骨架不会调用
        raise NotImplementedError("业务操作 Agent 由子图处理")

    # -- 意图识别 ---------------------------------------------------------------
    async def classify_intent(self, ctx: AgentContext) -> IntentResult:
        sid = ctx.request.session_id
        saved = await FlowStore(self.memory).load(sid, ctx.principal.user_id)
        history = history_as_messages(ctx.history, HISTORY_MESSAGES)
        names = await self._customer_names(ctx, history, saved)
        u = await understand(
            ctx.llm,
            message=ctx.message,
            saved=saved,
            history=history,
            masker=ctx.masker,
            customer_names=names,
            confirm_token=ctx.request.confirm_token,
        )
        if u.llm_outcome is not None:
            elapsed = u.llm_outcome.elapsed_ms
            ctx.tool_calls.append({"tool": "nl2api", "status": "success", "execution_time_ms": elapsed})
            if u.llm_outcome.used_backup:
                ctx.add_degraded("llm_backup")
        return IntentResult(
            name=u.intent,
            confidence=0.0 if u.route == "unknown" else 1.0,
            data={"understanding": u, "saved": saved},
        )

    async def _customer_names(self, ctx: AgentContext, history: list[dict[str, str]], saved: dict) -> list[str]:
        """本轮消息、近几条上文和正在办理的参数里出现的客户姓名，送 LLM 前换成 <CUST_n>（架构 4.10）。"""
        params = saved.get("params") or {}
        text = " ".join([ctx.message, *(m["content"] for m in history), *(str(v) for v in params.values())])
        start = time.perf_counter()
        stmt = (
            select(SysUser.real_name)
            .where(SysUser.user_type == "CUSTOMER", func.locate(SysUser.real_name, text) > 0)
            .distinct()
            .limit(CUSTOMER_NAME_LOOKUP_LIMIT)
        )
        names = {n for n in (await ctx.db.scalars(stmt)).all() if n and len(n) >= 2}
        logger.debug("客户姓名查找耗时 %.1f ms", (time.perf_counter() - start) * 1000)
        return sorted(names)
