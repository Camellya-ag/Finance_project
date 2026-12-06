"""业务操作子图的状态与跨轮状态存储（OQ-39，架构 3.2"图的实现细节"）。

图状态 OperatorState 继承骨架的 AgentGraphState（message、intent、result 等由骨架读写），私有字段分三类：
- 跨轮字段（FLOW_KEYS）：正在办理的意图、已抽到的参数、已解析的客户和产品、正在等什么、追问的槽位、
  候选列表、本流程发起的待确认令牌。每轮结束时序列化成 JSON 写回 Redis，下一轮由 classify_intent 取出。
- 节点之间：route（本轮属于确认、对候选的选择、新业务或补参、认不出）、outcome（判定节点的结论）。
- 本轮输出：status、reply、code、op_result、pending_confirm、persist（finish 节点据此保存、清空或保持跨轮状态）。

Redis：session:{id}:meta 这个 Hash 的 operator_state 字段（与短期记忆的 owner、turn_no，ConfirmStore 的
pending_confirm_token 共用同一个键，各自只读写自己的字段）。写完后用 ShortTermMemory.touch 续期，TTL 与会话一致
（空闲 30 分钟、最长 24 小时）。不用 LangGraph 的 checkpointer：重启不丢状态，也不另引依赖。
跨轮字段里的参数是未脱敏的原值（执行时要用），只存在服务端 Redis，不进响应、不进日志。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from app.ai.memory.short_term import ShortTermMemory, meta_key
from app.ai.workflows.base_graph import AgentGraphState

logger = logging.getLogger("app.agent.operator")

STATE_FIELD = "operator_state"

# 等待用户的什么：补参数、选客户、选产品、二次确认
Awaiting = Literal["slot", "customer", "product", "confirm"]
Route = Literal["confirm", "cancel", "select", "intent", "unknown"]

FLOW_KEYS: tuple[str, ...] = (
    "flow_intent",  # 正在办理的意图（中文，见 tools.INTENT_SPECS）
    "params",  # LLM 抽到的参数（已还原占位符、已规范化），未脱敏
    "customer_id",
    "product_id",
    "awaiting",
    "missing",  # 追问中的参数名（补参时用）
    "question",  # 上一轮的追问，答非所问时原样再问
    "candidates",  # 同名客户或产品候选（含 customer_id / product_id，只在服务端用）
    "confirm_token",  # 本流程发起、正在等确认的令牌
)


class OperatorState(AgentGraphState, total=False):
    # -- 跨轮 --
    flow_intent: str | None
    params: dict[str, Any]
    customer_id: int | None
    product_id: int | None
    awaiting: Awaiting | None
    missing: list[str]
    question: str | None
    candidates: list[dict[str, Any]]
    confirm_token: str | None
    # -- 节点之间 --
    route: Route
    outcome: str
    # -- 本轮输出 --
    status: str
    reply: str
    code: int | None
    op_result: dict[str, Any] | None
    pending_confirm: dict[str, Any] | None
    persist: Literal["save", "clear", "keep"]


def flow_view(state: dict[str, Any]) -> dict[str, Any]:
    """状态里需要跨轮保存的部分（去掉空值）。"""
    return {k: state[k] for k in FLOW_KEYS if state.get(k) not in (None, [], {})}


class FlowStore:
    """跨轮状态的读写：session:{id}:meta 的 operator_state 字段（JSON）。

    记录里带 user_id：读出时与当前用户不一致就当没有（会话归属已由入口校验，这里再防一层）。
    """

    def __init__(self, memory: ShortTermMemory) -> None:
        self._memory = memory

    async def load(self, session_id: str, user_id: int) -> dict[str, Any]:
        raw = await self._memory.redis.hget(meta_key(session_id), STATE_FIELD)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            logger.warning("业务操作状态无法解析，按空状态处理: session=%s", session_id)
            return {}
        if not isinstance(data, dict) or data.get("user_id") != user_id:
            return {}
        return {k: data[k] for k in FLOW_KEYS if k in data}

    async def save(self, session_id: str, user_id: int, state: dict[str, Any]) -> None:
        payload = json.dumps({**flow_view(state), "user_id": user_id}, ensure_ascii=False)
        await self._memory.redis.hset(meta_key(session_id), STATE_FIELD, payload)
        await self._memory.touch(session_id)  # TTL 跟会话一致

    async def clear(self, session_id: str) -> None:
        await self._memory.redis.hdel(meta_key(session_id), STATE_FIELD)
