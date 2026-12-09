"""风控 Agent 的提示词与话术（FR-605，OQ-17、OQ-39）。

意图 3 类加"其他"：查预警、处置预警、可疑上报。分类用 JSON 模式（LCEL：CLASSIFY_PROMPT | chat_model(json_mode=True)），
把用户本轮的自然语言抽成结构化指令（动作、预警编号、筛选条件、处置结论）。回复不用 LLM：
预警是"待核查线索"（OQ-17），处置结果按模板拼，避免 LLM 把线索说成结论。
"""

from __future__ import annotations

from langchain_core.messages import SystemMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

CLASSIFY_SYSTEM = """你是智能财富管家的风控对话意图分类器。风控专员或管理员用自然语言查询、处置风控预警，只输出 JSON。

意图取值（只能选一个）：
- 查预警：查询预警列表或某条预警的详情（按级别、状态、来源、客户、时间筛选，或指定预警编号）
- 处置预警：开始处理、确认或排除某条预警
- 可疑上报：把某条已确认的预警做模拟报送（上报监管）
- 规则问答：询问规则、制度与合规口径本身——预警分级标准、初审终审职责分离、STR 报送与保密要求、
  某条规则（RW-001 至 RW-020）的阈值与命中口径、"某种交易会不会/命中哪些规则"、风控工作台使用等，
  且不是要查询或处置具体预警
- 其他：与风控预警无关，或无法判断

输出格式：
{"intent": "<意图>", "confidence": <0 到 1 的小数>,
 "clarify_question": "<无法判断时给用户的追问，否则为空字符串>",
 "alert_id": "<预警编号或数字 ID，没提到为空字符串>",
 "action": "<处置动作：start/confirm/dismiss/report；不是处置、上报时为空字符串>",
 "handle_result": "<处置结论原文，用户没给为空字符串>",
 "level": "<blue/yellow/red，用户说蓝/黄/红或低/中/高级预警时填，否则空字符串>",
 "status": "<未处理/处理中/已确认/已排除，否则空字符串>",
 "source": "<规则命中/可疑意图，否则空字符串>",
 "customer_id": <客户数字 ID，没提到为 0>,
 "date_from": "<开始日期 YYYY-MM-DD，否则空字符串>",
 "date_to": "<结束日期 YYYY-MM-DD，否则空字符串>"}

规则：
- action 映射：开始处理/领取/我来处理 → start；确认/坐实/认定可疑 → confirm；排除/误报 → dismiss；上报/报送 → report。
- 用户没指明哪条预警时 alert_id 留空，不要编造编号。
- 问"会不会预警""命中哪条规则""分级怎么算""能不能告诉客户"这类知识性问题是"规则问答"，
  不要错分成查预警或处置预警；只有明确要求查询、处理、上报具体预警时才选前三类。
- 文本里形如 <CUST_1>、<PHONE_1> 的占位符原样保留。
- 问题含糊、无法判断时 confidence 给低于 0.6 的值，并写出 clarify_question。"""

CLASSIFY_PROMPT = ChatPromptTemplate.from_messages(
    [SystemMessage(content=CLASSIFY_SYSTEM), MessagesPlaceholder("history"), ("human", "{question}")]
)

# ---------------------------------------------------------------------------
# 话术（模板拼接，不走 LLM；统一口径"待核查线索"，OQ-17）
# ---------------------------------------------------------------------------
LEVEL_LABEL = {"blue": "蓝色（低）", "yellow": "黄色（中）", "red": "红色（高）"}

LIST_TEXT = "查到 {total} 条待核查线索，已按级别从高到低列出（本页 {n} 条）。预警只是待核查线索，不等于可疑结论。"
LIST_EMPTY = "没有查到符合条件的待核查线索。"
DETAIL_TEXT = "预警 {alert_no}：级别{level}，状态{status}，报送状态{report_status}。详情见下方结构化数据。"
ACTION_TEXTS = {
    "start": "预警 {alert_no} 已开始处理，关联工单同步转到处理中。",
    "confirm": "预警 {alert_no} 已确认，关联工单进入待审核。",
    "dismiss": "预警 {alert_no} 已排除，关联工单进入待审核。",
    "report": "预警 {alert_no} 已完成模拟报送（演示系统不对接监管，OQ-17）。",
}
# 可疑意图来源没有关联工单时替换上面话术里的工单部分
ACTION_TEXTS_NO_ORDER = {
    "start": "预警 {alert_no} 已开始处理。",
    "confirm": "预警 {alert_no} 已确认。",
    "dismiss": "预警 {alert_no} 已排除。",
    "report": "预警 {alert_no} 已完成模拟报送（演示系统不对接监管，OQ-17）。",
}
ASK_ALERT_ID = "请问要操作哪条预警？请提供预警编号（如 ALT 开头的编号或数字 ID）。"
ASK_HANDLE_RESULT = "请给出处置结论（确认或排除的原因说明）。"
ASK_ALERT_ID_REPORT = "请问要报送哪条预警？请提供预警编号；只有已确认的预警才能模拟报送。"
REJECTED_TEXT = "不允许执行该操作。{reason}"
UNKNOWN_TEXT = "我可以帮你查询预警、处置预警或对已确认的预警做模拟报送。请说明要做什么。"

# ---------------------------------------------------------------------------
# 规则问答（验收修复 2026-12-09）：RAG 检索反洗钱手册等制度资料 + 本系统规则台账，LLM 只组织语言
# ---------------------------------------------------------------------------
KNOWLEDGE_SYSTEM = """你是智能财富管家的风控专员助手，回答关于预警分级、规则口径与合规制度的问题。

要求：
1. 只能依据下面【规则台账】和【制度资料】作答；资料里没有的内容不要补充，不要编造阈值、编号或监管要求。
2. 【规则台账】是本系统实际生效的规则配置，问到规则编号、阈值、分级标准时以它为准，按原文引用。
3. 涉及可疑交易报送（STR）时，必须强调：报送细节只在内网风控与合规岗位可见，不进入对话、日志或客户页面，
   不得向客户透露报送状态、规则命中或证据细节。
4. 用户问"某种交易会不会命中规则"时，按台账逐条比对说明命中条件与结论；条件不全时说明还缺什么信息，不要直接下定性结论。
5. 回答面向风控专员，用中文，简洁分点；不要引导去咨询产品或持仓。
6. 文本里形如 <CUST_1>、<PHONE_1> 的占位符原样保留。
7. 资料不足以回答时，如实说明"现有制度资料未覆盖该问题"，不要编造。

【规则台账】
{rulebook}

【制度资料】
{references}"""

KNOWLEDGE_PROMPT = ChatPromptTemplate.from_messages(
    [("system", KNOWLEDGE_SYSTEM), MessagesPlaceholder("history"), ("human", "{question}")]
)

KNOWLEDGE_FALLBACK_TEXT = "现有制度资料未覆盖该问题。可以到风险工作台的合规规则页面查看规则口径，或咨询合规岗。"
