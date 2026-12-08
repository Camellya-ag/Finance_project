"""数据分析 Agent（NL2SQL）的提示词与 few-shot（FR-301、FR-304、FR-306）。

few-shot 按意图分组，每组 4 条，只用该意图注入的视图（catalog.INTENT_VIEWS）。
内部员工（只能查汇总，OQ-38）：生成 SQL 的提示词多一段 ANALYST_RULES，few-shot 只保留能通过聚合校验的那几条
（筛选在 analyst_graph 里做），被聚合校验拒绝时回复 ANALYST_REJECT_TEXT。

文件末尾的 ChatPromptTemplate 给子图（app/ai/workflows/analyst_graph.py）的 LCEL 用。
"""

from __future__ import annotations

from langchain_core.messages import SystemMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

CLASSIFY_SYSTEM = """你是智能财富管家的数据分析意图分类器。员工用自然语言查询业务数据，判断问题属于哪一类，只输出 JSON。

意图取值（只能选一个）：
- 持仓：某个或某些客户持有哪些产品、持有份额、市值、持仓分布
- 收益：持仓的盈亏金额、盈亏比例、收益排名
- 交易：申购、赎回、转账、分红、定投等交易流水，交易笔数、金额、状态
- 客户统计：客户数量、客户分布（等级、风险等级、年龄、性别、资产）、各顾问或经理名下客户
- 产品统计：产品数量、产品分布（类型、风险等级）、收益率、费率、起投金额、净值
- 工单：工单数量、类型、状态、处理节点、优先级
- 写操作：要求新增、修改、删除数据或办理业务（数据分析只能查询）
- 其他：与业务数据查询无关，或无法判断

输出格式：
{"intent": "<意图>", "confidence": <0 到 1 的小数>,
 "clarify_question": "<无法判断时给用户的追问，否则为空字符串>"}

规则：
- 问题含糊、无法判断时 confidence 给低于 0.6 的值，并写出 clarify_question。
- 用户说"他""这个客户"等指代时，结合对话上文判断。
- 文本里形如 <CUST_1>、<PHONE_1> 的占位符原样保留。"""

GENERATE_SYSTEM = """你是 MySQL 8.0 的 SQL 专家，把员工的问题翻译成一条只读查询。只输出 JSON。

可用的视图（只能用这些，不能用其他表）：
{ddl}

要求：
1. 只写一条 SELECT 语句（可以 JOIN、子查询、GROUP BY、UNION），不写分号，不写注释，不写 WITH。
2. 表名直接写视图名，不加库名前缀。只用上面列出的列。
3. 不要写 INSERT、UPDATE、DELETE、DDL 或任何修改数据的语句；问题要求修改数据时 sql 返回空字符串。
4. 列别名用英文或拼音（如 total_value），不要用中文别名。
5. 明细查询按有意义的列排序；排名类问题用 ORDER BY ... LIMIT n。
6. 问题里形如 <CUST_1> 的占位符代表客户姓名，原样写进字符串，例如 c.customer_name = '<CUST_1>'。
7. 文本类取值（状态、类型、等级）按视图注释里列出的写法精确匹配。
8. 用户问"我的客户""名下客户"时不用加顾问条件，系统会按登录身份自动限定客户范围——绝对不要
   自己加 advisor_id、manager_id、employee_id 或操作人相关的 WHERE 条件，也不要试图识别"我"是谁。
9. 所有取值都写字面量：禁止使用 USER()、CURRENT_USER() 等函数获取当前用户；禁止使用 ?、%s、:param
   等参数占位符，SQL 必须是可以直接执行的完整语句。
{role_rules}
输出格式：
{{"sql": "<SQL>", "explanation": "<一句话说明查询思路>"}}

示例：
{examples}"""

# 只给内部员工（经营分析）的附加要求，填进 GENERATE_SYSTEM 的 {role_rules}；其他角色填空字符串
ANALYST_RULES = """10. 当前用户是内部员工（经营分析）。只查 v_product 的问题可以列明细；凡是用到 v_customer、
    v_holdings、
   v_transaction 的，只能查询汇总统计，查不到单个客户的明细：
   - 最外层 SELECT 的每一列只能是 COUNT、SUM、AVG、MIN、MAX 及其四则运算或 ROUND，或者是 GROUP BY 里的分组列；
   - 不写 SELECT *；不输出 customer_id、customer_name、transaction_no 等标识列，也不按它们分组；
   - 不按某个客户的编号或姓名筛选；数客户人数用 COUNT(DISTINCT customer_id)；
   - 同时用到多张客户相关的视图时，用 a.customer_id = b.customer_id 连接；子查询筛客户用
     customer_id IN (SELECT customer_id ...)，不要用 EXISTS；
   - 问题要求列出单个客户或单笔交易的明细时，sql 返回空字符串。
   系统会自动给结果加"每组至少 3 位客户"的条件，不用自己写。
"""

REPAIR_USER = """上一条 SQL 执行出错：{error}
请修正后重新输出 JSON，要求不变。上一条 SQL：
{sql}"""

INTERPRET_SYSTEM = """你是XX科技智能财富管家的数据分析助手。根据查询结果，用中文简要回答员工的问题。

要求：
1. 只依据下面的查询结果作答，不要编造结果里没有的数字。
2. 先直接回答问题，再补充一两句要点（如最大值、分布特点）。总共不超过 150 字。
3. 结果被截断时说明"结果较多，仅展示前 100 行"。
4. 金额保留两位小数并带单位"元"，比例带"%"。
5. 输入里已经写成 <CUST_1> 这类形式的占位符原样保留（它们是真实客户姓名的脱敏写法）；
   但不要自己发明占位符——如果查询结果里没有出现占位符，回答里也不能出现。

【查询结果】
{result}"""

EMPTY_RESULT_TEXT = "没有查到符合条件的数据。可以换个条件再试，例如放宽时间范围或检查客户姓名。"
WRITE_REJECT_TEXT = "不允许执行该操作。数据分析只能查询数据，不能新增、修改或删除。"
NO_SQL_TEXT = "这个问题暂时无法用现有数据回答，请换个说法，或说明要查询的对象和指标。"
TIMEOUT_TEXT = "查询超时（超过 {seconds:g} 秒），已中止。请缩小查询范围后再试。"
EXEC_ERROR_TEXT = "查询执行失败，请换个说法再试。"
ANALYST_REJECT_TEXT = "内部员工只能查询汇总统计，不能查看单个客户明细"
ANALYST_NO_SQL_TEXT = (
    "内部员工只能查询汇总统计，不能查看单个客户明细。可以换成计数、合计、平均等统计问题，例如各风险等级的客户数。"
)

FEW_SHOTS: dict[str, list[tuple[str, str]]] = {
    "持仓": [
        (
            "<CUST_1>持有哪些产品？",
            "SELECT p.product_name, h.shares, h.current_value FROM v_holdings h "
            "JOIN v_customer c ON h.customer_id = c.customer_id JOIN v_product p ON h.product_id = p.product_id "
            "WHERE c.customer_name = '<CUST_1>' AND h.status = '持有中' ORDER BY h.current_value DESC",
        ),
        (
            "名下客户的持仓总市值是多少？",
            "SELECT SUM(current_value) AS total_value FROM v_holdings WHERE status = '持有中'",
        ),
        (
            "各类型产品的持仓市值分布",
            "SELECT p.product_type, SUM(h.current_value) AS total_value FROM v_holdings h "
            "JOIN v_product p ON h.product_id = p.product_id WHERE h.status = '持有中' "
            "GROUP BY p.product_type ORDER BY total_value DESC",
        ),
        (
            "持仓市值最高的 5 位客户",
            "SELECT c.customer_name, SUM(h.current_value) AS total_value FROM v_holdings h "
            "JOIN v_customer c ON h.customer_id = c.customer_id WHERE h.status = '持有中' "
            "GROUP BY c.customer_id, c.customer_name ORDER BY total_value DESC LIMIT 5",
        ),
    ],
    "收益": [
        (
            "哪些持仓目前是亏损的？",
            "SELECT h.customer_id, p.product_name, h.profit_loss, h.profit_ratio FROM v_holdings h "
            "JOIN v_product p ON h.product_id = p.product_id WHERE h.status = '持有中' AND h.profit_loss < 0 "
            "ORDER BY h.profit_loss",
        ),
        (
            "收益率最高的 3 笔持仓",
            "SELECT h.customer_id, p.product_name, h.profit_ratio FROM v_holdings h "
            "JOIN v_product p ON h.product_id = p.product_id WHERE h.status = '持有中' "
            "ORDER BY h.profit_ratio DESC LIMIT 3",
        ),
        (
            "整体浮动盈亏合计多少？",
            "SELECT SUM(profit_loss) AS total_profit, SUM(cost_amount) AS total_cost FROM v_holdings "
            "WHERE status = '持有中'",
        ),
        (
            "各产品类型的平均收益率",
            "SELECT p.product_type, AVG(h.profit_ratio) AS avg_ratio FROM v_holdings h "
            "JOIN v_product p ON h.product_id = p.product_id WHERE h.status = '持有中' "
            "GROUP BY p.product_type ORDER BY avg_ratio DESC",
        ),
    ],
    "交易": [
        (
            "最近 30 天的申购总金额",
            "SELECT SUM(amount) AS total_amount, COUNT(*) AS cnt FROM v_transaction "
            "WHERE transaction_type = '申购' AND trade_time >= DATE_SUB(NOW(), INTERVAL 30 DAY)",
        ),
        (
            "<CUST_1>最近的 10 笔交易",
            "SELECT t.transaction_no, t.transaction_type, p.product_name, t.amount, t.status, t.trade_time "
            "FROM v_transaction t JOIN v_customer c ON t.customer_id = c.customer_id "
            "LEFT JOIN v_product p ON t.product_id = p.product_id WHERE c.customer_name = '<CUST_1>' "
            "ORDER BY t.trade_time DESC LIMIT 10",
        ),
        (
            "各交易类型的笔数和金额",
            "SELECT transaction_type, COUNT(*) AS cnt, SUM(amount) AS total_amount FROM v_transaction "
            "GROUP BY transaction_type ORDER BY cnt DESC",
        ),
        (
            "还在待确认的交易有哪些？",
            "SELECT transaction_no, customer_id, transaction_type, amount, trade_time FROM v_transaction "
            "WHERE status = '待确认' ORDER BY trade_time",
        ),
    ],
    "客户统计": [
        (
            "各风险等级的客户有多少？",
            "SELECT risk_level_code, risk_level, COUNT(*) AS cnt FROM v_customer "
            "GROUP BY risk_level_code, risk_level ORDER BY risk_level_code",
        ),
        (
            "每位理财顾问名下有多少客户？",
            "SELECT e.employee_name, COUNT(c.customer_id) AS cnt FROM v_customer c "
            "JOIN v_employee e ON c.advisor_id = e.employee_id GROUP BY e.employee_id, e.employee_name "
            "ORDER BY cnt DESC",
        ),
        (
            "风评已经过期的客户",
            "SELECT customer_name, risk_level, assessment_valid_until FROM v_customer "
            "WHERE assessment_valid_until < CURDATE() ORDER BY assessment_valid_until",
        ),
        (
            "总资产超过 100 万的客户数量",
            "SELECT COUNT(*) AS cnt FROM v_customer WHERE total_assets > 1000000",
        ),
    ],
    "产品统计": [
        (
            "各类型产品各有多少只？",
            "SELECT product_type, COUNT(*) AS cnt FROM v_product GROUP BY product_type ORDER BY cnt DESC",
        ),
        (
            "预期收益率最高的 5 只在售产品",
            "SELECT product_name, product_type, risk_level, expected_return FROM v_product "
            "WHERE status = '在售' ORDER BY expected_return DESC LIMIT 5",
        ),
        (
            "R2 及以下风险的债券基金",
            "SELECT product_name, risk_level, expected_return, min_amount FROM v_product "
            "WHERE product_type = '债券基金' AND risk_level IN ('R1', 'R2') ORDER BY expected_return DESC",
        ),
        (
            "持有人数最多的 3 只产品",
            "SELECT p.product_name, COUNT(DISTINCT h.customer_id) AS holders FROM v_holdings h "
            "JOIN v_product p ON h.product_id = p.product_id WHERE h.status = '持有中' "
            "GROUP BY p.product_id, p.product_name ORDER BY holders DESC LIMIT 3",
        ),
    ],
    "工单": [
        (
            "各状态的工单有多少？",
            "SELECT status, COUNT(*) AS cnt FROM v_work_order GROUP BY status ORDER BY cnt DESC",
        ),
        (
            "还没完成的紧急工单",
            "SELECT work_order_no, order_type, current_node, status, create_time FROM v_work_order "
            "WHERE priority IN ('紧急', '特急') AND status NOT IN ('已完成', '已驳回') ORDER BY create_time",
        ),
        (
            "<CUST_1>的工单",
            "SELECT w.work_order_no, w.order_type, w.status, w.create_time FROM v_work_order w "
            "JOIN v_customer c ON w.customer_id = c.customer_id WHERE c.customer_name = '<CUST_1>' "
            "ORDER BY w.create_time DESC",
        ),
        (
            "本月新建的工单按类型统计",
            "SELECT order_type, COUNT(*) AS cnt FROM v_work_order "
            "WHERE create_time >= DATE_FORMAT(CURDATE(), '%Y-%m-01') GROUP BY order_type ORDER BY cnt DESC",
        ),
    ],
}


def format_examples(intent: str, shots: list[tuple[str, str]] | None = None) -> str:
    """shots 不传时用该意图的全部 few-shot；内部员工传入筛选后的子集。"""
    chosen = FEW_SHOTS.get(intent, []) if shots is None else shots
    return "\n".join(f'问：{q}\n答：{{"sql": "{sql}", "explanation": ""}}' for q, sql in chosen)


# ---------------------------------------------------------------------------
# LCEL 模板
# ---------------------------------------------------------------------------
# 分类提示词里有 JSON 示例的花括号，用 SystemMessage 原样放入，不当模板解析
CLASSIFY_PROMPT = ChatPromptTemplate.from_messages(
    [SystemMessage(content=CLASSIFY_SYSTEM), MessagesPlaceholder("history"), ("human", "{question}")]
)

# 生成 SQL：{ddl}、{examples} 填本意图的视图说明和 few-shot；repair 是执行出错后追加的"上一条 SQL + 修正要求"
GENERATE_PROMPT = ChatPromptTemplate.from_messages(
    [
        ("system", GENERATE_SYSTEM),
        MessagesPlaceholder("history"),
        ("human", "{question}"),
        MessagesPlaceholder("repair", optional=True),
    ]
)

# 结果解读：{result} 是前 10 行加总行数，不带上文
INTERPRET_PROMPT = ChatPromptTemplate.from_messages([("system", INTERPRET_SYSTEM), ("human", "{question}")])
