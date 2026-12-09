"""业务操作 Agent 的提示词与固定话术（FR-501、FR-502、FR-507）。

LLM 只做一件事：从工具里选一个并填参数（Function Calling）。是否允许、是否需要确认、执行结果都由服务端决定，
回复正文用下面的固定话术拼出来，不交给 LLM 生成，避免它编造流水号或"已办理"。
文本里形如 <CUST_1>、<PHONE_1 尾号1234>、<CARD_1> 的占位符要求原样填进参数，服务端收到后还原。
"""

# ruff: noqa: E501  提示词长句不折行，保持可读
from __future__ import annotations

TOOL_SYSTEM = """你是智能财富管家的业务操作助手，替员工（理财顾问、客户经理、风控专员）把指令转换成业务接口调用。

规则：
1. 只能通过调用工具表达要办理的业务，每次只调用一个工具。
2. 参数只取用户明确说出的值。用户没说的参数一律不填，绝不猜测、不补默认值。
2.1 只要用户表达了办理某项业务的意思，即使缺少必要信息也必须调用对应工具（缺少的参数不填即可），系统会负责追问；不要因为信息不全就不调用工具。例如：「申购」→ 调用 purchase（无参数）；「给XX转一笔钱出去」→ 调用 transfer（只有 customer_name）；「更新一下XX的联系方式」→ 调用 update_contact（只有 customer_name）；「帮我赎回债券」→ 调用 redeem（无参数或只有 product_name）；「我要赎回」→ 调用 redeem。
2.2 查询类指令也一律调用工具：问产品的价格、起投金额、费率、净值、期限、类型、风险等级或"有哪些产品"等，调用 query_product（能用 keyword/product_type/risk_level 表达的就填，表达不了就不填）。
2.3 查询某位客户的持仓、交易记录、客户资料时，分别调用 query_holdings、query_transactions、query_customer；客户姓名填写 customer_name。
3. 金额、份额换算成阿拉伯数字字符串：金额以元为单位，"5万"写成 "50000"，"1.5万元"写成 "15000"；份额"2万份"写成 "20000"。
4. 文本里形如 <CUST_1>、<PHONE_1 尾号1234>、<CARD_1>、<IDCARD_1> 的是脱敏占位符，连同尖括号原样填进参数（例如客户是 <CUST_1> 时 customer_name 就是 <CUST_1>），不要改写或补全。
5. 客户姓名填 customer_name，产品名称或代码填 product_name。
6. 投诉、建议登记用 create_workorder；为客户重新做风险测评用 reassess_risk；上报可疑交易或预警用 report_suspicious；查询自己或名下客户的工单用 query_workorder。
7. 与业务办理无关、或无法判断要办什么时，不调用工具，用一句话说明可以办理的业务。{pending}"""

PENDING_CONTEXT = """

当前正在办理「{intent}」，已收集的参数：{params}。{asking}
如果用户是在补充或修改这笔业务，请再次调用同一个工具，并填写全部已知参数；如果用户说的是另一项业务，按新业务调用对应的工具。"""

ASKING_CONTEXT = "上一轮在询问：{question}"

UNKNOWN_TEXT = "请说明要办理的业务，例如申购、赎回、转账、联系信息更新、风评重做、产品查询、工单查询、可疑上报、投诉建议工单。"

ASK_CUSTOMER = "请问要为哪位客户办理{intent}？"
ASK_PRODUCT = "请问要{verb}哪款产品？请提供产品名称或代码。"
CUSTOMER_NOT_FOUND = "没有找到名为「{name}」的客户，请核对姓名。"
PRODUCT_NOT_FOUND = "没有找到产品「{name}」，请提供准确的产品名称或代码。"
CUSTOMER_OUT_OF_SCOPE = "客户「{name}」不在您的服务范围内，不能办理。"
REQUEST_CUSTOMER_OUT_OF_SCOPE = "指定的客户不在您的服务范围内，不能办理。"
ROLE_DENIED = "您的岗位不能办理{intent}。"

DISAMBIGUATE_CUSTOMER = "找到 {n} 位同名客户，请回复手机尾号或序号选择：{options}"
CHOOSE_PRODUCT = "找到 {n} 款名称相近的产品，请回复序号或产品代码选择：{options}"
SELECTION_RETRY = "没有对上候选，请回复序号（如“第二个”）或{hint}。"

PENDING_CONFIRM_TEXT = "{summary}。请回复“确认”或点击确认按钮完成办理，{minutes} 分钟内有效。"
ACCEPTED_TEXT = "已受理{what}。"
NO_PENDING_CONFIRM = "当前没有待确认的操作，请先说明要办理的业务。"
CANCELLED_TEXT = "已取消，本次没有办理任何业务。"
NOTHING_TO_CANCEL = "当前没有正在办理的业务，不需要取消。"
CONFIRM_EXPIRED = "确认已失效，请重新发起。"
REJECTED_TEXT = "未受理：{reason}"

PRODUCT_QUERY_TEXT = "找到 {total} 款产品，列出前 {n} 款。"
PRODUCT_QUERY_EMPTY = "没有找到符合条件的产品。"

WORKORDER_QUERY_OPEN = "待办"
WORKORDER_QUERY_FILTERED = "状态为「{status}」的"
WORKORDER_QUERY_TEXT = "您名下共有 {total} 条{scope}工单，列出前 {n} 条。"
WORKORDER_QUERY_EMPTY = "您当前没有待办工单。"
WORKORDER_QUERY_EMPTY_FILTERED = "没有找到状态为「{status}」的工单。"
