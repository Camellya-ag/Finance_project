"""只读库 wealth_ro 的视图白名单、角色可用视图、意图到视图的映射（表设计 4.1，FR-301）。

- 白名单写在代码里，不放 yaml：它是安全边界，改动要走代码审查和测试（表设计原计划放 nl2sql_whitelist.yaml）。
- 带 customer_id 的视图在 CUSTOMER_SCOPED_VIEWS 里，行范围改写只认这个列名（架构 4.3）。
- 每个视图的说明文字（VIEW_DDL）只用于提示词，告诉 LLM 有哪些列、取值是什么，不参与校验。
- 内部员工（analyst）在 AGGREGATE_ONLY_ROLES 里：只能查汇总统计，聚合规则见 aggregate_guard.py（OQ-38）。
"""

from __future__ import annotations

from app.model.enums import RoleCode

VIEW_DDL: dict[str, str] = {
    "v_customer": """CREATE VIEW v_customer (  -- 客户，一行一个客户
  customer_id INT,              -- 客户编号
  customer_name VARCHAR,        -- 客户姓名
  gender VARCHAR,               -- 男/女
  age INT,                      -- 年龄（周岁）
  customer_level VARCHAR,       -- 普通/金卡/白金/钻石/私行
  account_status VARCHAR,       -- 正常/禁用/冻结/注销
  open_date DATE,               -- 开户日期
  risk_level VARCHAR,           -- 风险等级名称：保守型/稳健型/平衡型/进取型/激进型
  risk_level_code CHAR(2),      -- 风险等级代码 C1-C5
  risk_score DECIMAL,           -- 风评分数
  assessment_valid_until DATE,  -- 风评有效期至
  investment_experience VARCHAR,-- 0-1年/1-3年/3-5年/5-10年/10年以上
  occupation VARCHAR,           -- 职业
  annual_income_range VARCHAR,  -- 年收入区间
  total_assets DECIMAL,         -- 总资产（元）
  professional_investor VARCHAR,-- 专业投资者：否/认定中/是
  advisor_id INT,               -- 理财顾问的员工编号（v_employee.employee_id）
  manager_id INT                -- 客户经理的员工编号（v_employee.employee_id）
);""",
    "v_employee": """CREATE VIEW v_employee (  -- 员工
  employee_id INT,          -- 员工编号
  employee_name VARCHAR,    -- 员工姓名
  employee_role VARCHAR,    -- 理财顾问/客户经理/风控专员/管理员/内部员工
  account_status VARCHAR    -- 正常/禁用/冻结/注销
);""",
    "v_product": """CREATE VIEW v_product (  -- 理财产品
  product_id INT,               -- 产品编号
  product_code VARCHAR,         -- 产品代码
  product_name VARCHAR,         -- 产品名称
  product_type VARCHAR,         -- 货币基金/债券基金/混合基金/股票基金/银行理财/保险产品/信托产品/结构性存款
  risk_level CHAR(2),           -- 产品风险等级 R1-R5
  expected_return DECIMAL,      -- 预期年化收益率（%，4.5 表示 4.5%）
  min_amount DECIMAL,           -- 起投金额（元）
  term_days INT,                -- 期限天数，0 表示活期
  fund_manager VARCHAR,         -- 基金经理
  nav DECIMAL,                  -- 最新单位净值
  nav_date DATE,                -- 净值日期
  purchase_fee_rate DECIMAL,    -- 申购费率（%）
  redeem_fee_rate DECIMAL,      -- 赎回费率（%）
  status VARCHAR                -- 在售/暂停/到期/清盘
);""",
    "v_transaction": """CREATE VIEW v_transaction (  -- 交易流水
  transaction_id INT,           -- 交易编号
  transaction_no VARCHAR,       -- 交易流水号
  customer_id INT,              -- 客户编号
  product_id INT,               -- 产品编号（转账为空）
  transaction_type VARCHAR,     -- 申购/赎回/转账/分红/定投
  direction VARCHAR,            -- 仅转账：转入/转出
  fund_channel VARCHAR,         -- 账户/现金
  amount DECIMAL,               -- 交易金额（元）
  shares DECIMAL,               -- 成交份额
  nav DECIMAL,                  -- 成交净值
  fee DECIMAL,                  -- 手续费（元）
  status VARCHAR,               -- 待确认/已确认/已撤单/失败
  operator_id INT,              -- 经办员工编号
  counterparty_region VARCHAR,  -- 对手方国家或地区
  trade_time DATETIME,          -- 交易时间
  confirm_date DATE             -- 份额确认日
);""",
    "v_holdings": """CREATE VIEW v_holdings (  -- 持仓，一行是一个客户持有的一只产品
  holding_id INT,           -- 持仓编号
  customer_id INT,          -- 客户编号
  product_id INT,           -- 产品编号
  shares DECIMAL,           -- 持有份额
  cost_amount DECIMAL,      -- 成本金额（元）
  current_value DECIMAL,    -- 当前市值（元）
  profit_loss DECIMAL,      -- 盈亏金额（元），正数为盈利
  profit_ratio DECIMAL,     -- 盈亏比例（%，12.34 表示 +12.34%）
  status VARCHAR,           -- 持有中/已清仓
  first_buy_time DATETIME,  -- 首次买入时间
  last_trade_time DATETIME  -- 最近交易时间
);""",
    "v_risk_assessment": """CREATE VIEW v_risk_assessment (  -- 风险测评记录
  assessment_id INT,        -- 测评编号
  customer_id INT,          -- 客户编号
  assessment_date DATE,     -- 测评日期
  total_score INT,          -- 总分 0-100
  risk_level VARCHAR,       -- 保守型/稳健型/平衡型/进取型/激进型
  risk_level_code CHAR(2),  -- C1-C5
  assessor_type VARCHAR,    -- AI评估/人工评估
  valid_until DATE          -- 有效期至
);""",
    "v_risk_alert": """CREATE VIEW v_risk_alert (  -- 风控预警
  alert_id INT,             -- 预警编号
  alert_no VARCHAR,         -- 预警单号
  customer_id INT,          -- 客户编号
  alert_source VARCHAR,     -- 规则命中/可疑意图
  alert_type VARCHAR,       -- 大额交易/频繁交易/关联交易/异常登录/疑似洗钱
  alert_level VARCHAR,      -- 低/中/高
  confidence DECIMAL,       -- 置信度
  trigger_rules JSON,       -- 命中的规则编号数组
  status VARCHAR,           -- 未处理/处理中/已确认/已排除
  report_status VARCHAR,    -- 未上报/模拟报送
  handler_id INT,           -- 处理人员工编号
  create_time DATETIME,     -- 预警时间
  handle_time DATETIME      -- 处理时间
);""",
    "v_work_order": """CREATE VIEW v_work_order (  -- 工单
  work_order_id INT,        -- 工单编号
  work_order_no VARCHAR,    -- 工单号
  order_type VARCHAR,       -- 产品申购/产品赎回/资金转账/信息变更/投诉建议/风评重做/可疑交易上报
  sub_type VARCHAR,         -- 子类型
  customer_id INT,          -- 客户编号
  submitter_id INT,         -- 提交人员工编号
  handler_id INT,           -- 处理人员工编号
  current_node VARCHAR,     -- 初审/复核/完成
  priority VARCHAR,         -- 普通/紧急/特急
  status VARCHAR,           -- 待处理/处理中/待审核/已完成/已驳回
  create_time DATETIME,     -- 创建时间
  update_time DATETIME      -- 更新时间
);""",
}

ALL_VIEWS: frozenset[str] = frozenset(VIEW_DDL)

# 带客户维度的视图：顾问、经理查询时按 customer_id 改写行范围
CUSTOMER_SCOPED_VIEWS: frozenset[str] = frozenset(
    {"v_customer", "v_transaction", "v_holdings", "v_risk_assessment", "v_risk_alert", "v_work_order"}
)
SCOPE_COLUMN = "customer_id"

_STAFF_VIEWS = ALL_VIEWS - {"v_risk_alert"}

# 内部员工（经营分析，OQ-38）：客户、持仓、交易、产品 4 张，覆盖客户统计、持仓、收益、交易、产品统计 5 类意图。
# 不给 v_work_order、v_risk_alert（工单、预警不在其职责内）；不给 v_risk_assessment（风评明细不在其可用功能内，
# 风险等级分布用 v_customer 的 risk_level 即可）；不给 v_employee（员工姓名不是经营统计需要的，
# 按顾问、经理统计时用 v_customer 的 advisor_id、manager_id 分组）。
_ANALYST_VIEWS: frozenset[str] = frozenset({"v_customer", "v_holdings", "v_transaction", "v_product"})

# 角色 → 可查的视图。客户没有 NL2SQL 入口，不在表里；不认识的角色一律没有视图（失败即关闭）
ROLE_VIEWS: dict[RoleCode, frozenset[str]] = {
    RoleCode.ADVISOR: _STAFF_VIEWS,
    RoleCode.MANAGER: _STAFF_VIEWS,
    RoleCode.RISK_OFFICER: ALL_VIEWS,
    RoleCode.ADMIN: ALL_VIEWS,
    RoleCode.ANALYST: _ANALYST_VIEWS,
}

# 只能查汇总统计的角色：prepare_sql 对它们额外执行 aggregate_guard（含复检）
AGGREGATE_ONLY_ROLES: frozenset[RoleCode] = frozenset({RoleCode.ANALYST})

# 6 类查询意图（FR-306）→ 注入提示词的视图，每次不超过 3 张（表设计 4.1）
INTENT_VIEWS: dict[str, tuple[str, ...]] = {
    "持仓": ("v_holdings", "v_product", "v_customer"),
    "收益": ("v_holdings", "v_product"),
    "交易": ("v_transaction", "v_product", "v_customer"),
    "客户统计": ("v_customer", "v_employee"),
    "产品统计": ("v_product", "v_holdings"),
    "工单": ("v_work_order", "v_customer"),
}
INTENTS: tuple[str, ...] = tuple(INTENT_VIEWS)


def views_for_role(role: RoleCode | None) -> frozenset[str]:
    return ROLE_VIEWS.get(role, frozenset()) if role is not None else frozenset()


def requires_aggregate(role: RoleCode | None) -> bool:
    return role in AGGREGATE_ONLY_ROLES
