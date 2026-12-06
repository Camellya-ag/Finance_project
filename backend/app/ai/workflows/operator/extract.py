"""理解本轮输入：二次确认、对候选的选择、补参数或新业务（Function Calling）、认不出（FR-501、FR-502、FR-507）。

understand() 由 OperatorAgent.classify_intent 调用，结果放进 IntentResult.data，子图的 extract 节点据此合并参数。
call_tools() 是唯一调用 LLM 的地方：chat_model(masker=..., customer_names=...).bind_tools(TOOL_SCHEMAS)，
送出前姓名、手机号、卡号、证件号换成占位符，返回的工具参数里的占位符由 LLMClient 还原（架构 4.10）。
scripts/eval_operator.py 也直接调用 call_tools，评测的就是线上同一段抽取逻辑。

确定性规则先于 LLM（不花一次调用，也不让 LLM 有机会改写）：
- "确认"、"确定"这类整句，或请求带了 confirm_token → 走确认分支；
- 正在等选客户、选产品时，回复的是尾号、序号、产品代码或完整产品名 → 走选择分支；
- 正在追问单个金额或份额，回复整句就是一个数（"5万"、"20000 元"）→ 直接补这个参数。
"""

# ruff: noqa: E501  正则不折行，保持可读
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from app.ai.llm.client import LLMClient
from app.ai.prompts import operator as prompts
from app.ai.workflows.operator.tools import (
    SPEC_BY_INTENT,
    SPEC_BY_TOOL,
    TOOL_SCHEMAS,
    IntentSpec,
    normalize_number,
    sanitize_args,
)
from app.core.mask import PlaceholderMasker

logger = logging.getLogger("app.agent.operator")

HISTORY_MESSAGES = 6  # 带进提示词的最近上文条数（3 轮）
SELECTION_MAX_CHARS = 20  # 超过这个长度的回复不当作"选候选"，交给 LLM（避免把新指令里的数字误当尾号）

_CONFIRM_RE = re.compile(r"^(?:我)?(?:确认|确定)(?:办理|提交|执行|无误)?(?:了|的)?[。.!！~～\s]*$")
_CANCEL_RE = re.compile(
    r"^(?:我)?(?:取消|撤销|不办了?|不要了|算了|放弃)(?:吧|了)?(?:办理|这笔|这个|操作|申请)?(?:吧|了)?[。.!！~～\s]*$"
)
_ORDINALS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_ORDINAL_RE = re.compile(r"第\s*([0-9]{1,2}|[一二两三四五六七八九十])\s*(?:个|位|款|项|条|号)?")
_BARE_INDEX_RE = re.compile(r"^(?:选|要|就)?\s*([0-9]{1,2}|[一二两三四五六七八九十])\s*(?:个|位|款|号)?\s*(?:吧)?[。.!！\s]*$")
_TAIL_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")

CONFIRM_INTENT = "确认"
CANCEL_INTENT = "取消"
UNKNOWN_INTENT = "clarify"


def is_confirm_text(text: str) -> bool:
    return bool(_CONFIRM_RE.match((text or "").strip()))


def is_cancel_text(text: str) -> bool:
    """整句只表达"取消"（取消、不办了、算了、撤销……），不经 LLM。夹带新指令的句子交给 LLM 理解。"""
    return bool(_CANCEL_RE.match((text or "").strip()))


def _ordinal(token: str) -> int:
    return int(token) if token.isdigit() else _ORDINALS[token]


def pick_candidate(text: str, candidates: list[dict[str, Any]], kind: str) -> dict[str, Any] | None:
    """解析对候选的选择："尾号 5678""5678""第二个""2"、产品代码或完整产品名。认不出返回 None。"""
    t = (text or "").strip()
    if not t or len(t) > SELECTION_MAX_CHARS:
        return None
    if kind == "customer":
        for m in _TAIL_RE.finditer(t):
            hits = [c for c in candidates if c.get("phone_tail") == m.group(1)]
            if len(hits) == 1:
                return hits[0]
    else:
        lowered = t.lower()
        hits = [c for c in candidates if c.get("product_code") and c["product_code"].lower() in lowered]
        if len(hits) == 1:
            return hits[0]
        hits = [c for c in candidates if c.get("product_name") and c["product_name"] in t]
        if len(hits) == 1:
            return hits[0]
    m = _ORDINAL_RE.search(t) or _BARE_INDEX_RE.match(t)
    if m:
        idx = _ordinal(m.group(1))
        for c in candidates:
            if c.get("index") == idx:
                return c
    return None


# ---------------------------------------------------------------------------
# Function Calling
# ---------------------------------------------------------------------------
# 真实评测里 DeepSeek 常把 <CUST_2> 填成 CUST_2（丢了尖括号），PlaceholderMasker.restore 只认带尖括号的写法
# 也见过全角括号 ＜CUST_1＞、带引号 "<CUST_1>" 的写法，一并认
_BARE_PLACEHOLDER_RE = re.compile(r"(?<![A-Za-z0-9_])[<＜《]?(CUST|PHONE|IDCARD|CARD)_(\d+)((?: 尾号\d{4})?)[>＞》]?")


def restore_placeholders(masker: PlaceholderMasker, value: str) -> str:
    """还原工具参数里的占位符：先把丢了尖括号的写法补齐，再交给本请求的 masker 还原（不认识的编号原样保留）。

    LLMClient 已经还原过一次带尖括号的写法；对已还原的原值再跑一次不会改变它。
    """
    wrapped = _BARE_PLACEHOLDER_RE.sub(lambda m: f"<{m.group(1)}_{m.group(2)}{m.group(3)}>", value)
    return masker.restore(wrapped)


@dataclass
class ToolChoice:
    spec: IntentSpec
    args: dict[str, Any]  # 已经 sanitize_args
    raw_args: dict[str, Any] = field(default_factory=dict)


@dataclass
class CallOutcome:
    choice: ToolChoice | None
    used_backup: bool
    elapsed_ms: int


def build_messages(
    message: str, history: list[dict[str, str]], pending: dict[str, Any] | None
) -> list[BaseMessage]:
    """系统提示词（含正在办理的业务）+ 最近上文 + 本轮消息。脱敏由 chat_model 在送出前统一做。"""
    pending_text = ""
    if pending and pending.get("flow_intent"):
        question = pending.get("question")
        pending_text = prompts.PENDING_CONTEXT.format(
            intent=pending["flow_intent"],
            params=json.dumps(pending.get("params") or {}, ensure_ascii=False),
            asking=prompts.ASKING_CONTEXT.format(question=question) if question else "",
        )
    out: list[BaseMessage] = [SystemMessage(prompts.TOOL_SYSTEM.format(pending=pending_text))]
    for m in history[-HISTORY_MESSAGES:]:
        out.append(HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"]))
    out.append(HumanMessage(message))
    return out


async def call_tools(
    llm: LLMClient,
    *,
    message: str,
    history: list[dict[str, str]] | None = None,
    pending: dict[str, Any] | None = None,
    masker: PlaceholderMasker | None = None,
    customer_names: list[str] | tuple[str, ...] = (),
) -> CallOutcome:
    """让 LLM 选一个工具并填参数。没调用工具（或调用了未定义的工具）时 choice 为 None。"""
    model = llm.chat_model(masker=masker, customer_names=customer_names).bind_tools(TOOL_SCHEMAS)
    start = time.perf_counter()
    ai = await model.ainvoke(build_messages(message, history or [], pending))
    elapsed = int((time.perf_counter() - start) * 1000)
    used_backup = bool(getattr(ai, "response_metadata", {}).get("used_backup"))
    for tc in getattr(ai, "tool_calls", None) or []:
        spec = SPEC_BY_TOOL.get(str(tc.get("name")))
        if spec is None:
            continue
        raw = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        if masker is not None:
            raw = {k: restore_placeholders(masker, v) if isinstance(v, str) else v for k, v in raw.items()}
        return CallOutcome(ToolChoice(spec, sanitize_args(spec, raw), raw), used_backup, elapsed)
    if getattr(ai, "invalid_tool_calls", None):
        logger.warning("LLM 返回的工具参数不是合法 JSON，按认不出处理")
    return CallOutcome(None, used_backup, elapsed)


# ---------------------------------------------------------------------------
# 本轮属于哪一类
# ---------------------------------------------------------------------------
@dataclass
class Understanding:
    route: str  # confirm / cancel / select / intent / unknown
    intent: str  # 本轮意图名：确认、clarify 或 8 种意图之一
    args: dict[str, Any] = field(default_factory=dict)  # route=intent：本轮抽到的参数
    picked: dict[str, Any] | None = None  # route=select：选中的候选
    llm_outcome: CallOutcome | None = None


async def understand(
    llm: LLMClient,
    *,
    message: str,
    saved: dict[str, Any],
    history: list[dict[str, str]],
    masker: PlaceholderMasker,
    customer_names: list[str],
    confirm_token: str | None,
) -> Understanding:
    msg = (message or "").strip()
    if not confirm_token and is_cancel_text(msg):
        return Understanding("cancel", CANCEL_INTENT)
    if confirm_token or is_confirm_text(msg):
        return Understanding("confirm", CONFIRM_INTENT)

    flow_intent = saved.get("flow_intent")
    awaiting = saved.get("awaiting")
    if flow_intent in SPEC_BY_INTENT:
        if awaiting in ("customer", "product") and saved.get("candidates"):
            picked = pick_candidate(msg, saved["candidates"], awaiting)
            if picked is not None:
                return Understanding("select", flow_intent, picked=picked)
        missing = saved.get("missing") or []
        if awaiting == "slot" and len(missing) == 1 and missing[0] in SPEC_BY_INTENT[flow_intent].numeric:
            value = normalize_number(msg)
            if value is not None:
                return Understanding("intent", flow_intent, args={missing[0]: value})

    pending = saved if flow_intent and awaiting else None
    outcome = await call_tools(
        llm, message=msg, history=history, pending=pending, masker=masker, customer_names=customer_names
    )
    if outcome.choice is None:
        return Understanding("unknown", UNKNOWN_INTENT, llm_outcome=outcome)
    return Understanding("intent", outcome.choice.spec.intent, args=outcome.choice.args, llm_outcome=outcome)
