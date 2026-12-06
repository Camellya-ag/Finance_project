"""数据分析 Agent（FR-301 至 FR-306，架构 3.2、4.3，OQ-39）。

意图 6 类：持仓、收益、交易、客户统计、产品统计、工单；另有内部意图"写操作"（一律拒绝，不生成 SQL）。

每轮流程：
1. 意图分类（ctx.llm.chat_model() 加 ChatPromptTemplate，JSON 模式）；置信度低于 0.6 由骨架追问。
2. 授权（骨架的 authorize 节点）：入口权限 chat.analyst（客户没有，403）；请求里带 customer_id 时再做对象级判定；
   "写操作"要求 nl2sql.write，没有任何角色持有，403 并审计，不进子图、不生成 SQL。
3. 处理子图（app/ai/workflows/analyst_graph.py）：按意图注入视图说明和 few-shot → LLM 生成 SQL →
   pipeline.prepare_sql（sql_guard、行范围改写、限行、复检）→ pipeline.execute_prepared（缓存或 nl2sql_ro 只读执行）
   → 结果解读。执行报错把错误说明交给 LLM 修正一次；被 guard 拒绝的不修正，直接返回"不允许执行该操作"。
4. 结果解读只把前 10 行和总行数给 LLM（FR-304），送出前客户姓名换成占位符，证件、手机、银行卡同样替换。
5. 内部员工（OQ-38）也有 chat.analyst，但只能查汇总统计：指定 customer_id 时对象级授权一律 403，
   生成的 SQL 在 prepare_sql 里额外过聚合校验（app/ai/nl2sql/aggregate_guard.py）。

返回体在公共字段之外带 sql（实际执行的 SQL）、query_result {columns, rows, total_rows, truncated}、cached，
guard 拒绝时带 rejected。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar

from app.ai.agents.base import AgentBase, AgentContext, Handler, IntentResult
from app.ai.agents.registry import register_agent
from app.ai.nl2sql.catalog import INTENTS
from app.ai.nl2sql.guard import REJECT_MESSAGE
from app.ai.prompts import analyst as prompts
from app.ai.workflows.analyst_graph import build_analyst_graph, customer_names, history, invoke_json
from app.core.exceptions import ForbiddenError
from app.core.security.policy import CustomerResource

if TYPE_CHECKING:
    from langgraph.graph import StateGraph

logger = logging.getLogger("app.agent.analyst")

FALLBACK_TEXT = "抱歉，数据分析服务暂时不可用，请稍后重试。"
WRITE_INTENT = "写操作"
OTHER_INTENT = "其他"
ALL_LABELS = (*INTENTS, WRITE_INTENT, OTHER_INTENT)

_PERMISSION_BY_INTENT = {intent: "chat.analyst" for intent in INTENTS}
_PERMISSION_BY_INTENT[WRITE_INTENT] = "nl2sql.write"  # 没有任何角色持有：写操作请求必被拒绝并审计


@register_agent
class AnalystAgent(AgentBase):
    name: ClassVar[str] = "analyst"
    label: ClassVar[str] = "数据分析"
    entry_permission: ClassVar[str] = "chat.analyst"
    capabilities: ClassVar[frozenset[str]] = frozenset({"chat.analyst"})
    fallback_text: ClassVar[str] = FALLBACK_TEXT

    # -- 钩子 -------------------------------------------------------------------
    def _scenario_name(self) -> str:
        return "data_analysis"

    def required_permission(self, intent: str) -> str:
        return _PERMISSION_BY_INTENT.get(intent, "chat.unknown")  # 不认识的意图：失败即关闭

    def build_resource(self, ctx: AgentContext, intent: IntentResult) -> CustomerResource | None:
        # 指定了客户就要过对象级授权：顾问、经理只能指定名下客户
        target = ctx.request.customer_id
        return CustomerResource(target) if target is not None else None

    @classmethod
    def build_handler_graph(cls) -> StateGraph:
        return build_analyst_graph()

    def get_handler(self, intent: str) -> Handler:
        # 处理走子图，这个钩子不会被调用；万一被调用也失败即关闭
        raise ForbiddenError(REJECT_MESSAGE)

    # -- 意图分类 ----------------------------------------------------------------
    async def classify_intent(self, ctx: AgentContext) -> IntentResult:
        names = await customer_names(ctx)
        try:
            data = await invoke_json(
                ctx, prompts.CLASSIFY_PROMPT, {"history": history(ctx), "question": ctx.message}, names
            )
        except ValueError:
            logger.warning("数据分析意图分类输出无法解析为 JSON")
            return IntentResult(name="未知", confidence=0.0)
        name = str(data.get("intent", "")).strip()
        try:
            confidence = max(0.0, min(1.0, float(data.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0.0
        clarify = (data.get("clarify_question") or "").strip() or None
        if name not in ALL_LABELS or name == OTHER_INTENT:
            return IntentResult(name="未知", confidence=0.0, clarify_question=clarify)
        return IntentResult(name=name, confidence=confidence, clarify_question=clarify, data={"names": names})
