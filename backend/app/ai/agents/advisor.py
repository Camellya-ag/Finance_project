"""投顾 Agent（FR-405 至 FR-408，架构 3.2、4.1、4.8，OQ-39）。

意图 4 类：产品推荐、持仓分析、资产配置、对比分析。处理部分是 LangGraph 子图
（app/ai/workflows/advisor_graph.py，每类意图一个节点，节点与条件边见那里的说明），挂在骨架图的 handle 处。

- 入口权限 chat.advisor（理财顾问、风控专员、管理员；客户、客户经理 403）。理财顾问只能问名下客户：
  请求里的 customer_id 由骨架的 authorize 节点做对象级授权；问题里点名的客户由 GraphRAG 的实体识别逐个
  policy.authorize，全部不在名下 403。能力上限只含只读权限码，投顾不能下单。
- 产品推荐：只调用 app/service/recommendation.recommend（画像 → SuitabilityService 过滤 → 图谱增强 →
  rank_products → 理由）。风评过期、缺失或年龄熔断时不出推荐，如实说明原因。返回体带 recommendations、reasoning、
  risk_alert_notice。
- 持仓分析：MySQL 持仓 + 图谱行业分布（按市值乘行业权重，合计 100%）+ 持仓穿透到市场。图谱工具经
  langchain_adapter 调用，customer_id 用 bound_params 固定为已授权客户。图库不可用时只给 MySQL 持仓，
  并明确说"图谱服务不可用，无法判断行业穿透"，degraded 带 neo4j。
- 资产配置（FR-408，简版）：按画像风险等级取 weights.yaml 里的比例，对比当前持仓的产品类型占比。
- 对比分析：GraphRAG（实体识别 → 多跳查询 → 与向量检索按融合权重排序）。
- 意图分类与回答生成都用 ctx.llm.chat_model() 加 ChatPromptTemplate（LCEL），分类走 JSON 模式。
  事实由服务端算好放进提示词，LLM 只组织语言；送 LLM 前客户姓名、证件、手机、银行卡按 mask.py 换成占位符。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar

from app.ai.agents.base import AgentBase, AgentContext, Handler, IntentResult
from app.ai.agents.registry import register_agent
from app.ai.prompts import advisor as prompts
from app.ai.tools.neo4j_tool import Neo4jClient
from app.ai.workflows.advisor_graph import (
    INTENT_MECHANISM,
    INTENTS,
    build_advisor_graph,
    customer_names,
    history,
    invoke_json,
)
from app.core.exceptions import ForbiddenError
from app.core.security.policy import CustomerResource

if TYPE_CHECKING:
    from langgraph.graph import StateGraph

logger = logging.getLogger("app.agent.advisor")

FALLBACK_TEXT = "抱歉，投顾服务暂时不可用，请稍后重试。"
OTHER_INTENT = "其他"
ALL_LABELS = (*INTENTS, INTENT_MECHANISM, OTHER_INTENT)

_PERMISSION_BY_INTENT = {
    "产品推荐": "product.recommend",
    "持仓分析": "graph.view",
    "资产配置": "product.recommend",
    "对比分析": "graph.view",
    "机制解释": "chat.advisor",
}


@register_agent
class AdvisorAgent(AgentBase):
    name: ClassVar[str] = "advisor"
    label: ClassVar[str] = "投顾"
    entry_permission: ClassVar[str] = "chat.advisor"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {"chat.advisor", "product.recommend", "graph.view", "profile.view"}
    )
    fallback_text: ClassVar[str] = FALLBACK_TEXT
    clarify_default_text: ClassVar[str] = (
        "我不太确定您的意思。您可以让我推荐产品、分析客户持仓、给资产配置建议，"
        "或对比客户与产品；也可以问推荐排序口径、推荐理由依据和客户的记忆偏好，请具体说明。"
    )
    # 记忆闭环（OQ-52）：召回被咨询客户的长期记忆注入生成提示词 + 对话后自动抽取
    memory_recall: ClassVar[bool] = True
    memory_extraction: ClassVar[bool] = True

    def __init__(self, llm=None, memory=None, graph_client: Neo4jClient | None = None) -> None:
        super().__init__(llm, memory)
        self._graph_client = graph_client

    @property
    def graph_client(self) -> Neo4jClient | None:
        """子图节点用的图库客户端；None 时图谱工具用全局默认客户端。"""
        return self._graph_client

    # -- 钩子 -------------------------------------------------------------------
    def _scenario_name(self) -> str:
        return "investment_advice"

    def required_permission(self, intent: str) -> str:
        return _PERMISSION_BY_INTENT.get(intent, "chat.unknown")  # 不认识的意图：没有角色持有，失败即关闭

    def build_resource(self, ctx: AgentContext, intent: IntentResult) -> CustomerResource | None:
        # 请求里指定了客户就要过对象级授权：顾问只能指定名下客户
        target = ctx.request.customer_id
        return CustomerResource(target) if target is not None else None

    @classmethod
    def build_handler_graph(cls) -> StateGraph:
        return build_advisor_graph()

    def get_handler(self, intent: str) -> Handler:
        # 处理走子图，这个钩子不会被调用；万一被调用也失败即关闭
        raise ForbiddenError("不允许执行该操作")

    # -- 意图分类 ----------------------------------------------------------------
    async def classify_intent(self, ctx: AgentContext) -> IntentResult:
        names = await customer_names(ctx)
        try:
            data = await invoke_json(
                ctx, prompts.CLASSIFY_PROMPT, {"history": history(ctx), "question": ctx.message}, names
            )
        except ValueError:
            logger.warning("投顾意图分类输出无法解析为 JSON")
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
