"""业务操作子图的连线（OQ-39，架构 3.2）。由 OperatorAgent.build_handler_graph() 返回，骨架负责编译并挂到 handle 节点。

    START → extract ─┬─ route=confirm → confirm ─┬─ accepted → accepted
                     │                           ├─ reject   → reject
                     │                           └─ 没有待确认 → no_pending
                     ├─ route=cancel → cancel（作废本人经办的待确认令牌，清空跨轮状态）
                     ├─ route=unknown → clarify
                     └─ route=intent / select → authorize ─┬─ reject → reject
                                                           └─ resolve_customer ─┬─ ask → ask_more_info
                                                                                ├─ disambiguate → disambiguate_customer
                                                                                ├─ reject → reject
                                                                                └─ resolve_product ─┬─ ask → ask_more_info
                                                                                                    ├─ choose → choose_product
                                                                                                    └─ check_params ─┬─ ask → ask_more_info
                                                                                                                     └─ execute ─┬─ pending → await_confirm
                                                                                                                                 ├─ accepted → accepted
                                                                                                                                 └─ reject → reject
    所有输出节点 → finish → END

finish 按 persist 把跨轮状态写回 Redis（save / clear / keep），并产出 state["result"]（HandlerResult）。
"""

# ruff: noqa: E501  连线图与条件边映射不折行，保持可读
from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.ai.workflows.base_graph import AgentRun
from app.ai.workflows.operator import nodes
from app.ai.workflows.operator.state import OperatorState

OUTPUT_NODES = (
    "ask_more_info",
    "disambiguate_customer",
    "choose_product",
    "await_confirm",
    "accepted",
    "reject",
    "clarify",
    "no_pending",
    "cancel",
)


def _by_outcome(mapping: dict[str, str], default: str):
    def route(state: OperatorState) -> str:
        return mapping.get(state.get("outcome", ""), default)

    return route


def build_operator_graph() -> StateGraph:
    g = StateGraph(OperatorState, context_schema=AgentRun)
    g.add_node("extract", nodes.extract)
    g.add_node("authorize", nodes.authorize_intent)
    g.add_node("resolve_customer", nodes.resolve_customer)
    g.add_node("resolve_product", nodes.resolve_product)
    g.add_node("check_params", nodes.check_params)
    g.add_node("execute", nodes.execute)
    g.add_node("confirm", nodes.confirm)
    g.add_node("ask_more_info", nodes.ask_more_info)
    g.add_node("disambiguate_customer", nodes.disambiguate_customer)
    g.add_node("choose_product", nodes.choose_product)
    g.add_node("await_confirm", nodes.await_confirm)
    g.add_node("accepted", nodes.accepted)
    g.add_node("reject", nodes.reject)
    g.add_node("clarify", nodes.clarify)
    g.add_node("no_pending", nodes.no_pending)
    g.add_node("cancel", nodes.cancel)
    g.add_node("finish", nodes.finish)

    g.add_edge(START, "extract")
    g.add_conditional_edges("extract", nodes.route_after_extract, ["confirm", "cancel", "clarify", "authorize"])
    g.add_conditional_edges("confirm", nodes.route_after_confirm, ["accepted", "reject", "no_pending"])
    g.add_conditional_edges("authorize", _by_outcome({"reject": "reject"}, "resolve_customer"), ["reject", "resolve_customer"])
    g.add_conditional_edges(
        "resolve_customer",
        _by_outcome({"ask": "ask_more_info", "disambiguate": "disambiguate_customer", "reject": "reject"}, "resolve_product"),
        ["ask_more_info", "disambiguate_customer", "reject", "resolve_product"],
    )
    g.add_conditional_edges(
        "resolve_product",
        _by_outcome({"ask": "ask_more_info", "choose": "choose_product"}, "check_params"),
        ["ask_more_info", "choose_product", "check_params"],
    )
    g.add_conditional_edges("check_params", _by_outcome({"ask": "ask_more_info"}, "execute"), ["ask_more_info", "execute"])
    g.add_conditional_edges(
        "execute",
        _by_outcome({"pending": "await_confirm", "accepted": "accepted"}, "reject"),
        ["await_confirm", "accepted", "reject"],
    )
    for name in OUTPUT_NODES:
        g.add_edge(name, "finish")
    g.add_edge("finish", END)
    return g
