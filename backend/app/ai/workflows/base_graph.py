"""Agent 执行骨架的 LangGraph 图（架构 3.2，OQ-39）。

AgentBase.handle() / handle_stream() 每次请求跑一遍这张图。节点与条件边：

    START → recall → archive_user → classify
    classify ─┬─ 置信度低于 _intent_threshold() → clarify ─┐
              └─ 否则 → authorize → handle ─────────────────┴→ respond
    respond → finalize → archive_assistant → publish → END

- recall：召回短期记忆（不含本轮），分配轮次号。
- archive_user：用户消息先写归档、先进短期记忆（后面任何一步失败都不丢，OQ-21）。
- classify：调用 classify_intent 钩子；低置信时本轮意图记为 clarify。
- clarify：追问话术（IntentResult.clarify_question，没有就用默认话术），不进授权和处理。
- authorize：只调用 policy.authorize（角色 → Agent 能力上限 → 对象级），不在图里另写权限判断；不过就抛 ForbiddenError。
- handle：调用 get_handler(intent)(ctx)，产出 HandlerResult；子类提供了子图时，这个节点就是子图（见下）。
- respond：发 meta 事件，再把 HandlerResult 的 text 或 stream 逐块作为 delta 事件发出。
- finalize：回复脱敏（mask_text），组装 AgentReply，发 final 事件。
- archive_assistant：写助手消息的归档和短期记忆。
- publish：事件广播钩子 _publish_event。

事件（meta、delta、final）由节点用 get_stream_writer() 写出，AgentBase 以 astream(stream_mode="custom") 读取，
顺序与改造前一致。handle_stream 下节点每发一个事件都等消费方取走再继续（AgentRun.lockstep），
所以客户端断开时 LLM 流随之停止，部分归档的内容就是已经送出的 delta。

图在中途停下（任一节点抛异常、客户端断开）时，后面的节点不会执行；AgentBase 在 finally 里调用同样的
archive_assistant / publish_reply 补做：有完整回复写完整的，否则有多少写多少；LLM 主备都失败时写兜底话术。

子图扩展点（给业务操作 Agent 这类多步流程用：缺参追问、同名消歧、二次确认）：

    class MyState(AgentGraphState, total=False):       # 继承 AgentGraphState，私有字段只在子图里可见
        missing: list[str]

    async def ask_more(state: MyState, runtime: Runtime[AgentRun]) -> dict:
        ctx = runtime.context.ctx                         # AgentContext：db、principal、llm、masker、intent……
        return {"result": HandlerResult(text="请问申购金额是多少？", extras={"status": "need_more_info"})}

    class OperatorAgent(AgentBase):
        @classmethod
        def build_handler_graph(cls) -> StateGraph:
            g = StateGraph(MyState, context_schema=AgentRun)
            g.add_node("ask_more", ask_more)
            ...                                             # 自己的节点与条件边
            return g                                        # 不要 compile，骨架负责编译并挂到 handle 节点

        def get_handler(self, intent):                     # 仍是抽象钩子；挂了子图后不会被调用
            raise NotImplementedError

约定：子图读 state["intent"]（已通过授权的意图）和 runtime.context.ctx，结束时必须写出 state["result"]
（HandlerResult，text 或 stream 二选一）；子图里不要自己发事件（meta、delta 由 respond 节点统一发出）。
子图同样不带 checkpointer，跨轮状态（等待补参、待确认令牌等）由子类自己存 Redis。
子图里的业务授权仍然只调用 policy.authorize，适当性、二次确认与幂等仍然只在对应的 Service 里。

LLM 调工具（子图里用 ctx.llm.chat_model().bind_tools(...) 做 Function Calling）的规则：
- 骨架本身没有通用的"LLM 调工具"节点；工具调用只出现在子类的处理函数或子图里。
- LLM 给出的 tool_calls 只是"想调什么"，不能把参数原样交给工具执行。工具一律经
  app/ai/tools/langchain_adapter.py 适配后再执行，不要在子图里另写一份适配：
  - bound_params：服务端固定的参数，覆盖 LLM 给的同名参数。rag_search 的 access_scopes 必须在这里
    按角色注入（客户只给 {"公开"}，员工给 {"公开", "内部"}），不能由 LLM 提供。
  - before_call：工具执行前的检查。LLM 选出的客户或对象标识（如 customer_id）要么在这里过
    policy.authorize（对象级），要么用 bound_params 固定成已授权的值（如 ctx.request.customer_id）。
- 子图建工具时从 runtime.context.ctx 取 principal、request，构造上面两个钩子传给适配模块。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from langchain_core.runnables import RunnableConfig, RunnableLambda
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.ai.agents.base import (
    CLARIFY_INTENT,
    DEFAULT_CLARIFY_TEXT,
    AgentContext,
    AgentEvent,
    AgentReply,
    HandlerResult,
    IntentResult,
)
from app.ai.memory.short_term import write_archive_row
from app.ai.tracing import trace_span
from app.core.mask import mask_text
from app.core.security.policy import authorize
from app.service.memory_loop import run_extraction_pass

# 后台抽取任务的强引用集合：防止任务被 GC 提前回收（OQ-52）
_EXTRACTION_TASKS: set[asyncio.Task] = set()

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph

    from app.ai.agents.base import AgentBase


class AgentGraphState(TypedDict, total=False):
    """图状态：节点之间传递的本轮数据。依赖（db、principal、LLM 等）在 runtime context 里，不放进状态。"""

    message: str  # 本轮用户消息原文（图的输入）
    intent: IntentResult  # classify 的结果（同时写在 ctx.intent，handler 照旧从 ctx 读）
    intent_name: str  # 本轮归档、meta 事件用的意图名；低置信时为 clarify
    needs_clarify: bool  # 置信度低于阈值
    result: HandlerResult  # clarify / handle（或子图）的产出
    raw_text: str  # respond 拼好的原始回复（未脱敏）
    reply: AgentReply  # finalize 组装的回复


@dataclass
class AgentRun:
    """一次请求的运行依赖与记录，作为 LangGraph 的 runtime context 传给每个节点（子图里同样可用）。

    除了 ctx，其余字段是给图外兜底用的：图中途停下时，AgentBase 据此决定补写什么归档、是否补发事件广播。
    """

    ctx: AgentContext
    lockstep: bool = False  # True：每个事件送出后等消费方取走再继续（AgentBase._run 设置）
    user_archived: bool = False
    intent_name: str | None = None
    final_text: str | None = None
    reply: AgentReply | None = None
    assistant_archive_started: bool = False
    publish_started: bool = False
    _delivered: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def agent(self) -> AgentBase:
        return self.ctx.agent

    @property
    def archive_customer_id(self) -> int | None:
        return self.ctx.request.customer_id or self.ctx.request.principal.customer_id

    async def emit(self, event: AgentEvent) -> None:
        """在节点里发出一个事件；lockstep 时等消费方取走（AgentBase 调用 delivered()）再返回。"""
        writer = get_stream_writer()
        if self.lockstep:
            self._delivered.clear()
        writer(event)
        if self.lockstep:
            await self._delivered.wait()

    def delivered(self) -> None:
        self._delivered.set()


# ---------------------------------------------------------------------------
# 图内外共用的两步：助手消息归档、事件广播
# ---------------------------------------------------------------------------
async def archive_assistant(run: AgentRun, text: str | None) -> None:
    """写助手消息的归档与短期记忆；text 为空不写。只执行一次（先置标记，写失败也不在 finally 里重试）。"""
    run.assistant_archive_started = True
    if not text:
        return
    ctx = run.ctx
    req = ctx.request
    payload: dict[str, Any] | None = None
    if run.reply is not None:
        # final 事件的结构化数据（表格、图表、推荐、处置结果等）一并归档，
        # 历史接口据此回传，前端刷新后还原渲染；一次性确认令牌不落库。
        payload = run.reply.to_data()
        pending = payload.get("pending_confirm")
        if isinstance(pending, dict):
            # 直接 pop 会改到 run.reply.extras 里的同一个字典（to_data 只做浅合并），
            # 把响应里的令牌也删掉；拷贝一份再删，响应照常返回令牌
            payload["pending_confirm"] = {k: v for k, v in pending.items() if k != "confirm_token"}
    await write_archive_row(
        ctx.db,
        session_id=req.session_id,
        turn_no=ctx.turn_no,
        role="assistant",
        user_id=req.principal.user_id,
        agent_type=run.agent.label,
        content=text,
        customer_id=run.archive_customer_id,
        intent=run.intent_name,
        tool_calls=ctx.tool_calls,
        payload=payload,
        trace_id=req.trace_id,
    )
    await run.agent.memory.append(req.session_id, "assistant", text, turn_no=ctx.turn_no, intent=run.intent_name)


async def publish_reply(run: AgentRun) -> None:
    run.publish_started = True
    if run.reply is not None:
        await run.agent._publish_event(run.ctx, run.reply)


# ---------------------------------------------------------------------------
# 节点
# ---------------------------------------------------------------------------
async def recall(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    mem = ctx.agent.memory
    ctx.history = await mem.recall(ctx.request.session_id)
    ctx.turn_no = await mem.next_turn(ctx.request.session_id)
    # 长期记忆召回（OQ-52）：只对声明 memory_recall 的 Agent 启用；按"被咨询客户"取记忆，
    # 场景键取自 weights.yaml memory_rerank（中文键，见 app/service/memory_scene.py 的映射）。
    # 任何失败都降级为空记忆继续对话——记忆是增强信息，不能阻塞主链路。
    if ctx.agent.memory_recall:
        from app.service.memory_loop import recall_memories, touch_recall_counts
        from app.service.memory_scene import scene_for_agent

        customer_id = ctx.request.customer_id or ctx.principal.customer_id
        try:
            block, adopted = await recall_memories(ctx.db, customer_id, scene_for_agent(ctx.agent.name))
            ctx.memory_block = block
            ctx.memory_units_recalled = adopted
            ctx.memory_customer_id = customer_id if adopted else None
            if adopted and customer_id is not None:
                await touch_recall_counts(ctx.db, customer_id, adopted)
        except Exception:  # noqa: BLE001 - 召回失败降级为空记忆，不阻断对话
            import logging

            logging.getLogger("app.memory_loop").warning("长期记忆召回失败，降级为空记忆", exc_info=True)
            ctx.add_degraded("memory_recall")
            try:
                await ctx.db.rollback()
            except Exception as rb_exc:  # noqa: BLE001 - 回滚失败也只降级，不阻断对话
                logging.getLogger("app.memory_loop").debug("记忆召回失败后的会话回滚也失败: %s", type(rb_exc).__name__)
    return {}


async def archive_user(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    run = runtime.context
    ctx = run.ctx
    req = ctx.request
    masked_message = mask_text(req.message) or ""
    await write_archive_row(
        ctx.db,
        session_id=req.session_id,
        turn_no=ctx.turn_no,
        role="user",
        user_id=req.principal.user_id,
        agent_type=run.agent.label,
        content=req.message,
        customer_id=run.archive_customer_id,
        trace_id=req.trace_id,
    )
    await run.agent.memory.append(req.session_id, "user", masked_message, turn_no=ctx.turn_no)
    run.user_archived = True
    return {}


async def classify(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    run = runtime.context
    ctx = run.ctx
    intent = await run.agent.classify_intent(ctx)
    ctx.intent = intent
    needs_clarify = intent.confidence < run.agent._intent_threshold()
    run.intent_name = CLARIFY_INTENT if needs_clarify else intent.name
    return {"intent": intent, "intent_name": run.intent_name, "needs_clarify": needs_clarify}


def route_after_classify(state: AgentGraphState) -> Literal["clarify", "authorize"]:
    route = "clarify" if state["needs_clarify"] else "authorize"
    with trace_span("意图路由", "node", {"route": route}):
        return route


async def clarify(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    default_text = getattr(runtime.context.agent, "clarify_default_text", "") or DEFAULT_CLARIFY_TEXT
    return {"result": HandlerResult(text=state["intent"].clarify_question or default_text)}


async def authorize_intent(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    """授权：角色 → Agent 能力上限 → 对象级，全部交给 policy.authorize；任何一步不过抛 ForbiddenError。"""
    ctx = runtime.context.ctx
    agent = runtime.context.agent
    intent = state["intent"]
    permission = agent.required_permission(intent.name)
    resource = agent.build_resource(ctx, intent)
    # 判定快照存 ctx 供链路展示，避免 trace 埋点二次调用钩子
    ctx.authz_permission = permission
    ctx.authz_resource = type(resource).__name__ if resource is not None else "无对象"
    await authorize(
        ctx.principal,
        permission,
        resource,
        via_agent=agent.name,
        db=ctx.db,
    )
    return {}


async def handle(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    ctx = runtime.context.ctx
    return {"result": await runtime.context.agent.get_handler(state["intent"].name)(ctx)}


async def respond(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    run = runtime.context
    ctx = run.ctx
    result = state.get("result")
    if not isinstance(result, HandlerResult):
        raise TypeError("处理节点（或子图）必须产出 state['result']（HandlerResult）")
    await run.emit(
        AgentEvent(
            "meta",
            {
                "session_id": ctx.request.session_id,
                "trace_id": ctx.request.trace_id,
                "turn_no": ctx.turn_no,
                "intent": state["intent_name"],
                "confidence": state["intent"].confidence,
            },
        )
    )
    if result.stream is not None:
        parts: list[str] = []
        async for piece in result.stream:
            parts.append(piece)
            await run.emit(AgentEvent("delta", piece))
        raw = "".join(parts)
    else:
        raw = result.text or ""
        await run.emit(AgentEvent("delta", raw))
    return {"raw_text": raw}


async def finalize(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    run = runtime.context
    ctx = run.ctx
    result = state["result"]
    final_text = mask_text(state["raw_text"]) or ""
    reply = AgentReply(
        session_id=ctx.request.session_id,
        trace_id=ctx.request.trace_id,
        turn_no=ctx.turn_no,
        agent_type=run.agent.name,
        reply=final_text,
        intent=state["intent_name"],
        confidence=state["intent"].confidence,
        source_references=result.source_references,
        tool_calls=ctx.tool_calls,
        suggestions=result.suggestions,
        degraded=ctx.degraded,
        extras=result.extras,
    )
    run.final_text = final_text
    run.reply = reply
    await run.emit(AgentEvent("final", reply))
    return {"reply": reply}


async def archive_assistant_node(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    await archive_assistant(runtime.context, runtime.context.final_text)
    return {}


async def publish(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
    await publish_reply(runtime.context)
    _schedule_memory_extraction(runtime.context)
    return {}


def _schedule_memory_extraction(run: AgentRun) -> None:
    """记忆自动抽取的触发（OQ-52）：fire-and-forget 后台任务，不等待、不阻塞对话。

    触发口径：
    - 只对声明 memory_extraction 的 Agent（客服/投顾）；
    - 必须有确定归属的客户对象（被咨询客户，含员工代查）且本轮有助手回复文本；
    - clarify 轮（意图低置信追问）也抽取——客户在追问答复里同样可能自述偏好，是否
      有内容可抽由抽取提示词的"没有可抽取内容输出空"兜底；
    - 抽取失败、画像不存在、并发冲突都在 service 层降级，不影响这里。
    """
    ctx = run.ctx
    if not ctx.agent.memory_extraction or not run.final_text:
        return
    customer_id = ctx.request.customer_id or ctx.principal.customer_id
    if customer_id is None or not ctx.message.strip():
        return
    history = [{"role": m["role"], "content": m["content"]} for m in ctx.history[-6:]]
    task = asyncio.create_task(
        run_extraction_pass(
            customer_id=customer_id,
            user_message=ctx.message,
            assistant_text=run.final_text,
            history=history,
            trace_id=ctx.request.trace_id,
        )
    )
    _EXTRACTION_TASKS.add(task)
    task.add_done_callback(_EXTRACTION_TASKS.discard)


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------
def build_agent_graph(handler_graph: StateGraph | None = None, *, name: str = "agent") -> CompiledStateGraph:
    """组装并编译骨架图。handler_graph 是子类的子图（未编译），给出时替换 handle 节点。"""

    def _span_attrs(fn: Any, label: str, kind: str, state: AgentGraphState, runtime: Runtime[AgentRun],
                    result: dict[str, Any], attrs: dict[str, Any]) -> None:
        """按节点补充链路附加属性（OQ-42 口径：只放结构化摘要，不含提示词原文；编号/数字由
        tracing 层 protect_identifiers + mask_text 统一脱敏，这里不用单独处理）。"""
        ctx = runtime.context.ctx
        try:
            if kind == "intent" and ctx.intent is not None:
                intent = ctx.intent
                attrs.update(intent=intent.name, confidence=intent.confidence)
                if intent.name != state.get("intent_name"):
                    attrs["route"] = "追问" if state.get("needs_clarify") else intent.name
                if intent.standalone_query and intent.standalone_query != ctx.message:
                    attrs["standalone_query"] = intent.standalone_query
            elif label == "加载短期记忆":
                attrs["history_len"] = len(ctx.history)
                attrs["turn_no"] = ctx.turn_no
                if ctx.agent.memory_recall:
                    attrs["memory_recalled"] = len(ctx.memory_units_recalled)
                    if ctx.memory_units_recalled:
                        attrs["memory_tags"] = [u.get("tag") for u in ctx.memory_units_recalled]
                        # 召回的长期记忆明细（OQ-55）：标签、内容、置信度、重排分、证据截断，
                        # 单条压成一行字符串，前端按列表逐行展示
                        detail = []
                        for u in ctx.memory_units_recalled:
                            evidence = str(u.get("evidence") or "")
                            if len(evidence) > 30:
                                evidence = evidence[:30] + "…"
                            score = u.get("final_score")
                            score_text = f"{score:.2f}" if isinstance(score, int | float) else "-"
                            conf = u.get("confidence")
                            conf_text = f"{conf:.2f}" if isinstance(conf, int | float) else "-"
                            detail.append(
                                f"{u.get('tag')}={u.get('content')}"
                                f"（置信度 {conf_text}，重排分 {score_text}，依据：{evidence or '无'}）"
                            )
                        attrs["memory_items"] = detail
                    if "memory_recall" in ctx.degraded:
                        attrs["memory_recall"] = "degraded"
            elif label == "归档用户消息":
                attrs["turn_no"] = ctx.turn_no
                attrs["role"] = "user"
                attrs["content_len"] = len(ctx.message)
            elif label == "授权":
                if ctx.authz_permission:
                    attrs["permission"] = ctx.authz_permission
                    attrs["resource"] = ctx.authz_resource
                    attrs["result"] = "通过"
            elif label == "生成":
                handler_result = state.get("result")
                if isinstance(handler_result, HandlerResult):
                    attrs["stream"] = handler_result.stream is not None
                    if handler_result.source_references:
                        attrs["source_count"] = len(handler_result.source_references)
                if ctx.memory_units_recalled:
                    attrs["memory_injected"] = len(ctx.memory_units_recalled)
                raw = result.get("raw_text")
                if isinstance(raw, str):
                    attrs["reply_len"] = len(raw)
            elif label == "完成回复":
                reply = result.get("reply")
                if isinstance(reply, AgentReply):
                    attrs["intent"] = reply.intent
                    attrs["confidence"] = reply.confidence
                    attrs["suggestion_count"] = len(reply.suggestions or [])
                    if reply.degraded:
                        attrs["degraded"] = list(reply.degraded)
            elif label == "归档助手消息":
                attrs["turn_no"] = ctx.turn_no
                attrs["role"] = "assistant"
                if runtime.context.final_text:
                    attrs["content_len"] = len(runtime.context.final_text)
            elif label == "发布事件":
                attrs["published"] = bool(runtime.context.publish_started)
                if ctx.agent.memory_extraction:
                    attrs["memory_extraction"] = "已触发后台抽取" if runtime.context.final_text else "本轮无回复不抽取"
            elif label == "追问":
                intent = ctx.intent
                if intent is not None:
                    attrs["reason"] = f"意图置信度 {intent.confidence:.2f} 低于阈值"
        except Exception as exc:  # noqa: BLE001 - 链路记录不允许影响对话
            import logging

            logging.getLogger("app.ai.tracing").debug("链路附加属性填充失败: %s", type(exc).__name__)

    def traced(fn: Any, label: str, kind: str) -> Any:
        async def wrapped(state: AgentGraphState, runtime: Runtime[AgentRun]) -> dict[str, Any]:
            with trace_span(label, kind) as attrs:
                result = await fn(state, runtime)
                _span_attrs(fn, label, kind, state, runtime, result, attrs)
                return result
        return wrapped

    if handler_graph is not None:
        def trace_child(runnable: Any, node_name: str) -> RunnableLambda:
            async def invoke(state: Any, config: RunnableConfig) -> Any:
                kind = "confirm" if node_name in {"confirm", "await_confirm"} else (
                    "guard" if node_name in {"authorize", "guard", "check_params"} else "node"
                )
                with trace_span(f"子图：{node_name}", kind) as attrs:
                    result = await runnable.ainvoke(state, config)
                    if isinstance(result, dict):
                        handler_result = result.get("result")
                        if isinstance(handler_result, HandlerResult):
                            extras = handler_result.extras or {}
                            summary: dict[str, Any] = {}
                            if extras.get("constraints"):
                                summary["constraints"] = extras["constraints"]
                            if isinstance(extras.get("purchasable"), list):
                                summary["product_count"] = len(extras["purchasable"])
                            if isinstance(extras.get("sources"), list) and extras["sources"]:
                                summary["source_count"] = len(extras["sources"])
                            if isinstance(extras.get("holdings"), list):
                                summary["holding_count"] = len(extras["holdings"])
                            if isinstance(extras.get("transactions"), list):
                                summary["transaction_count"] = len(extras["transactions"])
                            if extras.get("fallback"):
                                summary["fallback"] = True
                            attrs.update(summary)
                            text = handler_result.text or ""
                            if text:
                                attrs["reply_len"] = len(text)
                    return result
            return RunnableLambda(invoke, name=f"trace_{node_name}")

        for node_name, spec in handler_graph.nodes.items():
            spec.runnable = trace_child(spec.runnable, node_name)

    g = StateGraph(AgentGraphState, context_schema=AgentRun)
    g.add_node("recall", traced(recall, "加载短期记忆", "memory"))
    g.add_node("archive_user", traced(archive_user, "归档用户消息", "archive"))
    g.add_node("classify", traced(classify, "意图识别", "intent"))
    g.add_node("clarify", traced(clarify, "追问", "node"))
    g.add_node("authorize", traced(authorize_intent, "授权", "guard"))
    g.add_node("handle", handler_graph.compile(name=f"{name}_handler") if handler_graph is not None
               else traced(handle, "处理", "node"))
    g.add_node("respond", traced(respond, "生成", "node"))
    g.add_node("finalize", traced(finalize, "完成回复", "node"))
    g.add_node("archive_assistant", traced(archive_assistant_node, "归档助手消息", "archive"))
    g.add_node("publish", traced(publish, "发布事件", "event"))

    g.add_edge(START, "recall")
    g.add_edge("recall", "archive_user")
    g.add_edge("archive_user", "classify")
    g.add_conditional_edges("classify", route_after_classify, {"clarify": "clarify", "authorize": "authorize"})
    g.add_edge("clarify", "respond")
    g.add_edge("authorize", "handle")
    g.add_edge("handle", "respond")
    g.add_edge("respond", "finalize")
    g.add_edge("finalize", "archive_assistant")
    g.add_edge("archive_assistant", "publish")
    g.add_edge("publish", END)
    return g.compile(name=name)
