"""Agent 名 → weights.yaml memory_rerank 场景键的映射（OQ-52）。

weights.yaml 的场景键是中文（需求文档 SCENARIO_WEIGHTS 原样），Agent 的 _scenario_name()
返回的是英文标识（D2 留下的钩子，从未接线）。两边不一致时以本映射为唯一转换处：
未知 Agent 回落默认场景"知识检索"（与 confidence.rerank 对未知场景的回落口径一致）。

客服对话的记忆用途是辅助回答客户问题，最接近"客户画像"场景（重时效与基础置信分）；
投顾推荐/分析的记忆用途是辅助投资建议，用"产品推荐"场景（重语义）。
"""

from __future__ import annotations

from app.service.confidence import DEFAULT_SCENE

# Agent name → memory_rerank 场景键
AGENT_SCENE: dict[str, str] = {
    "customer": "客户画像",
    "advisor": "产品推荐",
}


def scene_for_agent(agent_name: str) -> str:
    return AGENT_SCENE.get(agent_name, DEFAULT_SCENE)
