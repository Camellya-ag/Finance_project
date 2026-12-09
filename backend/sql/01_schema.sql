-- =====================================================================
-- 智能财富管家系统 业务库 DDL（14 张表：需求的 10 张核心表 + 4 张 RBAC 表）
-- 依据：output/03-系统设计/表设计.md
-- 要求：本机 MySQL 8.0.17+（CHECK 约束、JSON 默认值、JSON_OVERLAPS），不使用 Docker 中的 MySQL
-- 约定：金额 DECIMAL，不用浮点；时间为北京时间（应用每个连接 SET time_zone='+08:00'，不改全局设置）；
--       库内枚举取值按需求文档 §3 原文，代码里的英文枚举在 app/model/enums.py 映射；
--       不建物理外键，表间关联为逻辑外键：每个引用列都建索引，引用存在性由写入方的服务层校验，
--       孤儿数据用 03_integrity_check.sql 巡检。
-- =====================================================================

CREATE DATABASE IF NOT EXISTS wealth DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE wealth;

-- ---------------------------------------------------------------------
-- 表1 sys_user 统一用户表：客户与员工共用，user_type 区分
-- ---------------------------------------------------------------------
CREATE TABLE sys_user (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '用户ID，被各表的 *_id 列引用（逻辑外键）',
  username        VARCHAR(64)  NOT NULL COMMENT '登录账号，唯一',
  password_hash   VARCHAR(255) NOT NULL COMMENT 'bcrypt 哈希，不存明文',
  user_type       VARCHAR(16)  NOT NULL COMMENT 'CUSTOMER=客户，EMPLOYEE=员工',
  employee_role   VARCHAR(32)  NULL     COMMENT '仅员工：理财顾问/风控专员/客户经理/管理员/内部员工',
  customer_level  VARCHAR(16)  NULL     COMMENT '仅客户：普通/金卡/白金/钻石/私行',
  status          VARCHAR(16)  NOT NULL DEFAULT '正常' COMMENT '正常/禁用/冻结/注销',
  real_name       VARCHAR(64)  NOT NULL COMMENT '姓名，员工视图只显示姓',
  gender          VARCHAR(4)   NULL     COMMENT '男/女',
  birth_date      DATE         NULL     COMMENT '出生日期，年龄由此计算',
  id_card         VARCHAR(18)  NULL     COMMENT '证件号，敏感，不进只读库',
  phone           VARCHAR(20)  NULL     COMMENT '手机号，敏感，不进只读库',
  email           VARCHAR(128) NULL     COMMENT '电子邮箱，不进只读库',
  address         VARCHAR(255) NULL     COMMENT '居住地址，不进只读库',
  bank_card       VARCHAR(32)  NULL     COMMENT '本人结算银行卡号，敏感，不进只读库',
  open_date       DATE         NULL     COMMENT '客户开户日期（RW-007、RW-017）',
  close_time      DATETIME     NULL     COMMENT '销户时间（RW-007）',
  last_login_time DATETIME     NULL     COMMENT '最近登录时间',
  create_time     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_username (username),
  KEY idx_type_role (user_type, employee_role),
  KEY idx_customer_level (customer_level),
  KEY idx_real_name (real_name),
  KEY idx_id_card (id_card),
  KEY idx_phone (phone),
  CONSTRAINT ck_user_type   CHECK (user_type IN ('CUSTOMER', 'EMPLOYEE')),
  CONSTRAINT ck_user_kind   CHECK (
    -- 每个 IN 前都加 IS NOT NULL：NULL IN (...) 结果为 NULL，CHECK 会把 NULL 当作通过
    (user_type = 'EMPLOYEE' AND employee_role IS NOT NULL
       AND employee_role IN ('理财顾问', '风控专员', '客户经理', '管理员', '内部员工') AND customer_level IS NULL)
    OR
    (user_type = 'CUSTOMER' AND employee_role IS NULL AND customer_level IS NOT NULL
       AND customer_level IN ('普通', '金卡', '白金', '钻石', '私行'))
  ),
  CONSTRAINT ck_user_status CHECK (status IN ('正常', '禁用', '冻结', '注销')),
  CONSTRAINT ck_user_gender CHECK (gender IS NULL OR gender IN ('男', '女')),
  CONSTRAINT ck_user_close  CHECK ((status = '注销') = (close_time IS NOT NULL))
) ENGINE = InnoDB COMMENT = '统一用户表';

-- ---------------------------------------------------------------------
-- 表2 fin_customer_profile 客户画像主表：与 sys_user 一对一
-- ---------------------------------------------------------------------
CREATE TABLE fin_customer_profile (
  id                     BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  customer_id            BIGINT UNSIGNED NOT NULL COMMENT '客户ID，一对一关联 sys_user',
  advisor_id             BIGINT UNSIGNED NULL COMMENT '负责的理财顾问（OQ-22）',
  manager_id             BIGINT UNSIGNED NULL COMMENT '负责的客户经理（OQ-22）',
  risk_level             VARCHAR(16)  NULL COMMENT '正式风险等级名称：保守型/稳健型/平衡型/进取型/激进型',
  risk_level_code        CHAR(2)      NULL COMMENT '正式风险等级代码 C1-C5，适当性只比较此列（OQ-11）',
  risk_score             INT          NULL COMMENT '最近一次风评问卷总分 0-100',
  judge_score            INT          NULL COMMENT '画像研判四维总分 0-100（OQ-25）',
  judge_level_code       CHAR(2)      NULL COMMENT '画像研判等级 C1-C5',
  need_manual_review     TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '1=需人工审核：研判与问卷不一致，或年龄熔断',
  assessment_valid_until DATE         NULL COMMENT '最近一次风评有效期，冗余自 fin_risk_assessment，适当性检查用',
  investment_experience  VARCHAR(16)  NULL COMMENT '投资经验：0-1年/1-3年/3-5年/5-10年/10年以上',
  occupation             VARCHAR(64)  NULL COMMENT '职业',
  annual_income_range    VARCHAR(32)  NULL COMMENT '年收入区间（展示用）',
  annual_income          DECIMAL(18,2) NULL COMMENT '申报年收入（元），0 表示无收入（FR-205、RW-006）',
  total_assets           DECIMAL(18,2) NULL COMMENT '总资产规模（元）',
  asset_allocation       JSON NULL COMMENT '资产配置偏好，如 {"股票":30,"债券":40}',
  product_preference     JSON NULL COMMENT '产品偏好，如 {"基金":["混合型","债券型"]}',
  confidence_score       DECIMAL(5,2) NULL COMMENT '画像置信度 0.00-1.00',
  professional_investor  VARCHAR(8)   NOT NULL DEFAULT '否' COMMENT '专业投资者认定：否/认定中/是。认定中按普通投资者处理',
  is_pep                 TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '1=政治公众人物或其关联人（RW-013）',
  identity_changed_at    DATETIME     NULL COMMENT '关键身份信息（手机号、地址等）最近变更时间（RW-015）',
  memory_units           JSON NOT NULL DEFAULT (JSON_ARRAY()) COMMENT '标签记忆单元列表，结构见表设计',
  tag_conflicts          JSON NOT NULL DEFAULT (JSON_ARRAY()) COMMENT '标签冲突记录（FR-203）',
  profile_version        INT UNSIGNED NOT NULL DEFAULT 1 COMMENT '乐观锁版本号，每次更新加 1',
  create_time            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_customer (customer_id),
  KEY idx_advisor (advisor_id),
  KEY idx_manager (manager_id),
  KEY idx_risk_level_code (risk_level_code),
  KEY idx_total_assets (total_assets),
  CONSTRAINT ck_profile_level CHECK (
    (risk_level IS NULL AND risk_level_code IS NULL)
    OR (risk_level IS NOT NULL AND risk_level_code IS NOT NULL
        AND (risk_level, risk_level_code) IN (('保守型','C1'), ('稳健型','C2'), ('平衡型','C3'), ('进取型','C4'), ('激进型','C5')))
  ),
  CONSTRAINT ck_profile_judge  CHECK (judge_level_code IS NULL OR judge_level_code IN ('C1','C2','C3','C4','C5')),
  CONSTRAINT ck_profile_score  CHECK ((risk_score IS NULL OR risk_score BETWEEN 0 AND 100) AND (judge_score IS NULL OR judge_score BETWEEN 0 AND 100)),
  CONSTRAINT ck_profile_conf   CHECK (confidence_score IS NULL OR confidence_score BETWEEN 0 AND 1),
  CONSTRAINT ck_profile_money  CHECK ((annual_income IS NULL OR annual_income >= 0) AND (total_assets IS NULL OR total_assets >= 0)),
  CONSTRAINT ck_profile_pro    CHECK (professional_investor IN ('否', '认定中', '是')),
  CONSTRAINT ck_profile_exp    CHECK (investment_experience IS NULL OR investment_experience IN ('0-1年','1-3年','3-5年','5-10年','10年以上')),
  CONSTRAINT ck_profile_json   CHECK (JSON_TYPE(memory_units) = 'ARRAY' AND JSON_TYPE(tag_conflicts) = 'ARRAY')
) ENGINE = InnoDB COMMENT = '客户画像主表';

-- ---------------------------------------------------------------------
-- 表3 fin_product 理财产品表
-- ---------------------------------------------------------------------
CREATE TABLE fin_product (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  product_code      VARCHAR(32)  NOT NULL COMMENT '产品代码，唯一，如 F000001',
  product_name      VARCHAR(128) NOT NULL COMMENT '产品名称',
  product_type      VARCHAR(32)  NOT NULL COMMENT '货币基金/债券基金/混合基金/股票基金/银行理财/保险产品/信托产品/结构性存款',
  risk_level        CHAR(2)      NOT NULL COMMENT '产品风险等级 R1-R5',
  expected_return   DECIMAL(7,4) NULL COMMENT '预期年化收益率（%，4.5000 表示 4.5%）',
  min_amount        DECIMAL(16,2) NOT NULL DEFAULT 0 COMMENT '起投金额（元）',
  term_days         INT          NOT NULL DEFAULT 0 COMMENT '期限天数，0=活期',
  fund_manager      VARCHAR(64)  NULL COMMENT '基金经理姓名（基金类）',
  nav               DECIMAL(12,6) NULL COMMENT '最新单位净值',
  nav_date          DATE         NULL COMMENT '最新净值日期',
  purchase_fee_rate DECIMAL(6,4) NOT NULL DEFAULT 0 COMMENT '申购费率（%）',
  redeem_fee_rate   DECIMAL(6,4) NOT NULL DEFAULT 0 COMMENT '赎回费率（%）',
  status            VARCHAR(16)  NOT NULL DEFAULT '在售' COMMENT '在售/暂停/到期/清盘',
  create_time       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_product_code (product_code),
  KEY idx_type_risk_status (product_type, risk_level, status),
  KEY idx_risk_status (risk_level, status),
  KEY idx_fund_manager (fund_manager),
  CONSTRAINT ck_product_type   CHECK (product_type IN ('货币基金','债券基金','混合基金','股票基金','银行理财','保险产品','信托产品','结构性存款')),
  CONSTRAINT ck_product_risk   CHECK (risk_level IN ('R1','R2','R3','R4','R5')),
  CONSTRAINT ck_product_status CHECK (status IN ('在售','暂停','到期','清盘')),
  CONSTRAINT ck_product_num    CHECK (min_amount >= 0 AND term_days >= 0 AND (nav IS NULL OR nav > 0)
                                      AND purchase_fee_rate >= 0 AND redeem_fee_rate >= 0)
) ENGINE = InnoDB COMMENT = '理财产品表';

-- ---------------------------------------------------------------------
-- 表4 fin_transaction 交易流水表
--   status 是份额确认状态（T+1），与 Redis 里的"二次确认"无关：
--   二次确认通过之前不写本表。
-- ---------------------------------------------------------------------
CREATE TABLE fin_transaction (
  id                   BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  transaction_no       VARCHAR(64)  NOT NULL COMMENT '交易流水号，全局唯一（日期+雪花ID）',
  idempotency_key      VARCHAR(64)  NULL COMMENT '幂等键，唯一；种子数据可为空',
  customer_id          BIGINT UNSIGNED NOT NULL COMMENT '交易客户',
  product_id           BIGINT UNSIGNED NULL COMMENT '交易产品；转账为空',
  transaction_type     VARCHAR(16)  NOT NULL COMMENT '申购/赎回/转账/分红/定投',
  direction            VARCHAR(8)   NULL COMMENT '仅转账：转入/转出；其他类型为空',
  fund_channel         VARCHAR(8)   NOT NULL DEFAULT '账户' COMMENT '资金渠道：账户/现金（RW-001 统计现金类）',
  amount               DECIMAL(18,2) NULL COMMENT '交易金额（元）。赎回在份额确认时才有金额',
  shares               DECIMAL(18,4) NULL COMMENT '成交份额。申购在份额确认时才有份额',
  nav                  DECIMAL(12,6) NULL COMMENT '成交净值',
  fee                  DECIMAL(12,2) NOT NULL DEFAULT 0 COMMENT '手续费（元）',
  status               VARCHAR(16)  NOT NULL DEFAULT '待确认' COMMENT '待确认/已确认/已撤单/失败（份额确认状态）',
  operator_id          BIGINT UNSIGNED NULL COMMENT '经办员工（理财顾问或客户经理）',
  counterparty_account VARCHAR(64)  NULL COMMENT '转账对手方账号，敏感，不进只读库',
  counterparty_name    VARCHAR(128) NULL COMMENT '转账对手方户名，不进只读库',
  counterparty_region  VARCHAR(64)  NULL COMMENT '对手方国家或地区；高风险与离岸名单在风控配置（RW-011、RW-020）',
  payer_name           VARCHAR(64)  NULL COMMENT '申购资金来源账户户名，空表示本人（RW-014），不进只读库',
  source               VARCHAR(16)  NOT NULL DEFAULT '业务操作' COMMENT '业务操作/监测提交/种子数据',
  trade_time           DATETIME     NOT NULL COMMENT '交易发生时间，规则时间窗按此计算',
  confirm_date         DATE         NULL COMMENT '份额确认日：15:00 前下一交易日，之后再顺延一日',
  confirm_time         DATETIME     NULL COMMENT '实际确认时间',
  monitored_at         DATETIME     NULL COMMENT '风控监测完成时间，空表示未监测（逐笔监测的幂等标记）',
  create_time          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_transaction_no (transaction_no),
  UNIQUE KEY uk_idempotency_key (idempotency_key),
  KEY idx_customer_time (customer_id, trade_time),
  KEY idx_product_time (product_id, trade_time),
  KEY idx_status_confirm (status, confirm_date),
  KEY idx_monitor (monitored_at, trade_time),
  KEY idx_counterparty (counterparty_account),
  KEY idx_operator (operator_id),
  CONSTRAINT ck_txn_type    CHECK (transaction_type IN ('申购','赎回','转账','分红','定投')),
  CONSTRAINT ck_txn_dir     CHECK ((transaction_type = '转账' AND direction IS NOT NULL AND direction IN ('转入','转出'))
                                   OR (transaction_type <> '转账' AND direction IS NULL)),
  CONSTRAINT ck_txn_product CHECK ((transaction_type = '转账') = (product_id IS NULL)),
  CONSTRAINT ck_txn_channel CHECK (fund_channel IN ('账户','现金')),
  CONSTRAINT ck_txn_status  CHECK (status IN ('待确认','已确认','已撤单','失败')),
  CONSTRAINT ck_txn_source  CHECK (source IN ('业务操作','监测提交','种子数据')),
  CONSTRAINT ck_txn_num     CHECK ((amount IS NULL OR amount > 0) AND (shares IS NULL OR shares > 0)
                                   AND (nav IS NULL OR nav > 0) AND fee >= 0),
  CONSTRAINT ck_txn_qty     CHECK (amount IS NOT NULL OR shares IS NOT NULL)
) ENGINE = InnoDB COMMENT = '交易流水表';

-- ---------------------------------------------------------------------
-- 表5 fin_holdings 持仓表：同一客户同一产品一条
-- ---------------------------------------------------------------------
CREATE TABLE fin_holdings (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  customer_id     BIGINT UNSIGNED NOT NULL COMMENT '持仓客户',
  product_id      BIGINT UNSIGNED NOT NULL COMMENT '持有产品',
  shares          DECIMAL(18,4) NOT NULL DEFAULT 0 COMMENT '持有份额（已确认）',
  frozen_shares   DECIMAL(18,4) NOT NULL DEFAULT 0 COMMENT '赎回待确认冻结的份额，可赎回 = shares - frozen_shares',
  cost_amount     DECIMAL(18,2) NOT NULL DEFAULT 0 COMMENT '成本金额（元）',
  current_value   DECIMAL(18,2) NOT NULL DEFAULT 0 COMMENT '当前市值（元）= shares × 最新净值',
  profit_loss     DECIMAL(18,2) NOT NULL DEFAULT 0 COMMENT '盈亏金额（元）',
  profit_ratio    DECIMAL(8,4)  NOT NULL DEFAULT 0 COMMENT '盈亏比例（%，12.3400 表示 +12.34%）',
  status          VARCHAR(16)   NOT NULL DEFAULT '持有中' COMMENT '持有中/已清仓',
  first_buy_time  DATETIME NULL COMMENT '首次买入时间',
  last_trade_time DATETIME NULL COMMENT '最近交易时间',
  create_time     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_customer_product (customer_id, product_id),
  KEY idx_product_status (product_id, status),
  CONSTRAINT ck_holding_status CHECK (status IN ('持有中','已清仓')),
  CONSTRAINT ck_holding_shares CHECK (shares >= 0 AND frozen_shares >= 0 AND frozen_shares <= shares),
  CONSTRAINT ck_holding_clear  CHECK (status = '持有中' OR shares = 0)
) ENGINE = InnoDB COMMENT = '持仓表';

-- ---------------------------------------------------------------------
-- 表6 fin_risk_assessment 风险评估记录表：每次风评一条，不覆盖
-- ---------------------------------------------------------------------
CREATE TABLE fin_risk_assessment (
  id                    BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  request_id            VARCHAR(64)  NOT NULL COMMENT '提交请求ID，唯一，重复提交只记一次（FR-207）',
  customer_id           BIGINT UNSIGNED NOT NULL COMMENT '被评估客户',
  assessment_date       DATE         NOT NULL COMMENT '评估日期',
  questionnaire_version VARCHAR(16)  NOT NULL COMMENT '问卷版本，题目在 config_data/questionnaire.yaml',
  total_score           INT          NOT NULL COMMENT '总分 0-100',
  risk_level            VARCHAR(16)  NOT NULL COMMENT '评定结果名称：保守型/稳健型/平衡型/进取型/激进型',
  risk_level_code       CHAR(2)      NOT NULL COMMENT '评定结果代码 C1-C5',
  answers               JSON         NOT NULL COMMENT '答题详情 [{"q":1,"a":"B","score":5}, ...]，不进只读库',
  assessor_type         VARCHAR(16)  NOT NULL COMMENT 'AI评估/人工评估',
  operator_id           BIGINT UNSIGNED NULL COMMENT '经办员工；客户自评为空',
  valid_until           DATE         NOT NULL COMMENT '有效期至 = assessment_date + 1 年',
  create_time           DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_request (request_id),
  KEY idx_customer_date (customer_id, assessment_date),
  KEY idx_operator (operator_id),
  CONSTRAINT ck_assess_score    CHECK (total_score BETWEEN 0 AND 100),
  CONSTRAINT ck_assess_level    CHECK ((risk_level, risk_level_code) IN
                                       (('保守型','C1'), ('稳健型','C2'), ('平衡型','C3'), ('进取型','C4'), ('激进型','C5'))),
  CONSTRAINT ck_assess_type     CHECK (assessor_type IN ('AI评估','人工评估')),
  CONSTRAINT ck_assess_valid    CHECK (valid_until > assessment_date),
  CONSTRAINT ck_assess_answers  CHECK (JSON_TYPE(answers) = 'ARRAY')
) ENGINE = InnoDB COMMENT = '风险评估记录表';

-- ---------------------------------------------------------------------
-- 表7 fin_risk_alert 风控预警表：规则命中与客服可疑意图两种来源
-- ---------------------------------------------------------------------
CREATE TABLE fin_risk_alert (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  alert_no        VARCHAR(32)  NOT NULL COMMENT '预警编号，如 ALT20261204000001',
  customer_id     BIGINT UNSIGNED NOT NULL COMMENT '被预警客户',
  alert_source    VARCHAR(16)  NOT NULL COMMENT '规则命中/可疑意图',
  alert_type      VARCHAR(32)  NOT NULL COMMENT '大额交易/频繁交易/关联交易/异常登录/疑似洗钱',
  alert_level     VARCHAR(8)   NOT NULL COMMENT '预警级别：低=蓝，中=黄，高=红',
  confidence      DECIMAL(3,2) NOT NULL COMMENT '置信度：蓝 0.40，黄 0.65，红 0.85（OQ-28）',
  trigger_rules   JSON NOT NULL DEFAULT (JSON_ARRAY()) COMMENT '命中的规则编号 ["RW-002","RW-009"]；可疑意图为空数组',
  rule_version    VARCHAR(32)  NULL COMMENT '规则配置版本；可疑意图为空',
  trigger_detail  TEXT         NULL COMMENT '触发详情：每条规则的命中依据（已脱敏）',
  history_hits    JSON NOT NULL DEFAULT (JSON_ARRAY()) COMMENT '30 天窗口内同客户同规则的历史命中 [{"alert_id":1,"rule":"RW-002"}]',
  transaction_ids JSON NOT NULL DEFAULT (JSON_ARRAY()) COMMENT '关联交易ID列表',
  session_id      VARCHAR(64)  NULL COMMENT '可疑意图来源会话',
  status          VARCHAR(16)  NOT NULL DEFAULT '未处理' COMMENT '未处理/处理中/已确认/已排除',
  report_status   VARCHAR(16)  NOT NULL DEFAULT '未上报' COMMENT '未上报/模拟报送（OQ-17，不对接监管）',
  handler_id      BIGINT UNSIGNED NULL COMMENT '处理人（风控专员）',
  handle_result   TEXT         NULL COMMENT '处置结论，确认或排除时必填',
  handle_time     DATETIME     NULL COMMENT '处置时间',
  create_time     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_alert_no (alert_no),
  KEY idx_customer_time (customer_id, create_time),
  KEY idx_status_level (status, alert_level),
  KEY idx_source_time (alert_source, create_time),
  KEY idx_handler (handler_id),
  CONSTRAINT ck_alert_source CHECK (alert_source IN ('规则命中','可疑意图')),
  CONSTRAINT ck_alert_type   CHECK (alert_type IN ('大额交易','频繁交易','关联交易','异常登录','疑似洗钱')),
  CONSTRAINT ck_alert_level  CHECK (alert_level IN ('低','中','高')),
  CONSTRAINT ck_alert_conf   CHECK ((alert_level, confidence) IN (('低',0.40), ('中',0.65), ('高',0.85))),
  CONSTRAINT ck_alert_status CHECK (status IN ('未处理','处理中','已确认','已排除')),
  CONSTRAINT ck_alert_report CHECK (report_status IN ('未上报','模拟报送')),
  CONSTRAINT ck_alert_done   CHECK (status NOT IN ('已确认','已排除')
                                    OR (handler_id IS NOT NULL AND handle_result IS NOT NULL AND handle_time IS NOT NULL)),
  CONSTRAINT ck_alert_rules  CHECK ((alert_source = '规则命中') = (JSON_LENGTH(trigger_rules) > 0)),
  CONSTRAINT ck_alert_json   CHECK (JSON_TYPE(trigger_rules) = 'ARRAY' AND JSON_TYPE(history_hits) = 'ARRAY'
                                    AND JSON_TYPE(transaction_ids) = 'ARRAY')
) ENGINE = InnoDB COMMENT = '风控预警表';

-- ---------------------------------------------------------------------
-- 表8 biz_work_order 通用业务工单表
-- ---------------------------------------------------------------------
CREATE TABLE biz_work_order (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  work_order_no  VARCHAR(64)  NOT NULL COMMENT '工单编号，如 WO20261204xxxx',
  order_type     VARCHAR(32)  NOT NULL COMMENT '产品申购/产品赎回/资金转账/信息变更/投诉建议/风评重做/可疑交易上报',
  sub_type       VARCHAR(32)  NULL COMMENT '子类型，如 信息变更→手机号变更',
  customer_id    BIGINT UNSIGNED NOT NULL COMMENT '关联客户',
  submitter_id   BIGINT UNSIGNED NOT NULL COMMENT '提交人（员工代办或系统账号）',
  handler_id     BIGINT UNSIGNED NULL COMMENT '当前处理人',
  reviewer_id    BIGINT UNSIGNED NULL COMMENT '审核人（管理员）',
  current_node   VARCHAR(32)  NOT NULL DEFAULT '初审' COMMENT '初审/复核/完成',
  priority       VARCHAR(8)   NOT NULL DEFAULT '普通' COMMENT '普通/紧急/特急',
  status         VARCHAR(16)  NOT NULL DEFAULT '待处理' COMMENT '待处理/处理中/待审核/已完成/已驳回',
  biz_content    JSON         NULL COMMENT '业务内容，按 order_type 结构各异，不进只读库',
  flow_log       JSON NOT NULL DEFAULT (JSON_ARRAY()) COMMENT '状态迁移记录 [{"from","to","by","at","note"}]',
  alert_id       BIGINT UNSIGNED NULL COMMENT '关联预警（可疑交易上报）',
  transaction_id BIGINT UNSIGNED NULL COMMENT '关联交易（申购、赎回、转账）',
  create_time    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_work_order_no (work_order_no),
  KEY idx_type_status (order_type, status),
  KEY idx_handler_status (handler_id, status),
  KEY idx_customer_time (customer_id, create_time),
  KEY idx_priority_status (priority, status),
  KEY idx_alert (alert_id),
  KEY idx_transaction (transaction_id),
  KEY idx_submitter (submitter_id),
  KEY idx_reviewer (reviewer_id),
  CONSTRAINT ck_wo_type     CHECK (order_type IN ('产品申购','产品赎回','资金转账','信息变更','投诉建议','风评重做','可疑交易上报')),
  CONSTRAINT ck_wo_node     CHECK (current_node IN ('初审','复核','完成')),
  CONSTRAINT ck_wo_priority CHECK (priority IN ('普通','紧急','特急')),
  CONSTRAINT ck_wo_status   CHECK (status IN ('待处理','处理中','待审核','已完成','已驳回')),
  CONSTRAINT ck_wo_alert    CHECK ((order_type = '可疑交易上报') = (alert_id IS NOT NULL)),
  CONSTRAINT ck_wo_flow     CHECK (JSON_TYPE(flow_log) = 'ARRAY')
) ENGINE = InnoDB COMMENT = '通用业务工单表';

-- ---------------------------------------------------------------------
-- 表9 conversation_archive 会话归档表：每轮写入，内容已脱敏
-- ---------------------------------------------------------------------
CREATE TABLE conversation_archive (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id  VARCHAR(64)  NOT NULL COMMENT '会话ID',
  turn_no     INT UNSIGNED NOT NULL COMMENT '轮次号，从 1 开始',
  role        VARCHAR(16)  NOT NULL COMMENT 'user/assistant/system',
  user_id     BIGINT UNSIGNED NOT NULL COMMENT '对话用户，会话归属以此为准',
  agent_type  VARCHAR(32)  NOT NULL COMMENT '客服/投顾/风控/数据分析/业务操作',
  customer_id BIGINT UNSIGNED NULL COMMENT '本轮涉及的客户（员工代客户咨询时）',
  intent      VARCHAR(32)  NULL COMMENT '识别出的意图',
  content     MEDIUMTEXT   NOT NULL COMMENT '对话内容（脱敏后）',
  tool_calls  JSON         NULL COMMENT '工具调用记录（脱敏后）[{"tool","input","output","status","execution_time_ms"}]',
  trace_id    VARCHAR(64)  NULL COMMENT '链路追踪ID',
  create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_session_turn_role (session_id, turn_no, role),
  KEY idx_user_time (user_id, create_time),
  KEY idx_agent_time (agent_type, create_time),
  KEY idx_customer (customer_id),
  CONSTRAINT ck_conv_role  CHECK (role IN ('user','assistant','system')),
  CONSTRAINT ck_conv_agent CHECK (agent_type IN ('客服','投顾','风控','数据分析','业务操作'))
) ENGINE = InnoDB COMMENT = '会话归档表';

-- ---------------------------------------------------------------------
-- conversation_session 会话表：会话级状态，归档保留作审计
-- ---------------------------------------------------------------------
CREATE TABLE conversation_session (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id        VARCHAR(64) NOT NULL COMMENT '会话ID',
  user_id           BIGINT UNSIGNED NOT NULL COMMENT '会话所有者',
  agent_type        VARCHAR(32) NOT NULL COMMENT '客服/投顾/风控/数据分析/业务操作',
  customer_id       BIGINT UNSIGNED NULL COMMENT '员工代客户咨询时涉及的客户',
  title             VARCHAR(100) NOT NULL COMMENT '会话标题',
  is_deleted        TINYINT(1) NOT NULL DEFAULT 0 COMMENT '软删除标记',
  deleted_time      DATETIME NULL COMMENT '删除时间',
  last_message_time DATETIME NOT NULL COMMENT '最近消息时间',
  create_time       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_session_id (session_id),
  KEY idx_user_agent_deleted_time (user_id, agent_type, is_deleted, last_message_time),
  KEY idx_customer (customer_id)
) ENGINE = InnoDB COMMENT = '会话表';

-- ---------------------------------------------------------------------
-- 表10 fin_knowledge_meta 金融知识元数据表：一份文档一个版本一行
-- ---------------------------------------------------------------------
CREATE TABLE fin_knowledge_meta (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT 'Milvus 切片的 source_id 指向此列',
  doc_key           VARCHAR(64)  NOT NULL COMMENT '文档标识，同一文档的各版本相同',
  knowledge_type    VARCHAR(32)  NOT NULL COMMENT '产品说明/政策法规/FAQ/操作指南/市场研报',
  title             VARCHAR(255) NOT NULL COMMENT '文档标题',
  source_file       VARCHAR(255) NOT NULL COMMENT '来源文件名',
  minio_path        VARCHAR(512) NOT NULL COMMENT 'MinIO 路径 bucket/object_key',
  milvus_collection VARCHAR(128) NOT NULL COMMENT 'Milvus 集合名',
  version           VARCHAR(32)  NOT NULL COMMENT '版本号，如 v1、v2',
  status            VARCHAR(16)  NOT NULL DEFAULT '草稿' COMMENT '有效/过期/草稿',
  access_scope      VARCHAR(8)   NOT NULL DEFAULT '公开' COMMENT '公开/内部（FR-108，内部资料不对客户召回）',
  content           MEDIUMTEXT   NULL COMMENT '文档正文，Milvus 或 Embedding 不可用时关键词检索用',
  content_hash      CHAR(64)     NULL COMMENT '正文 SHA-256，重复上传判定',
  chunk_count       INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '切片数',
  embedding_model   VARCHAR(64)  NULL COMMENT '生成向量所用模型',
  uploaded_by       BIGINT UNSIGNED NULL COMMENT '上传人',
  expire_at         DATETIME     NULL COMMENT '过期时间：政策默认 1 年，产品默认半年（DR-06）',
  active_doc_key    VARCHAR(64) GENERATED ALWAYS AS (CASE WHEN status = '有效' THEN doc_key END) STORED
                    COMMENT '派生列：保证同一文档只有一个有效版本',
  create_time       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_doc_version (doc_key, version),
  UNIQUE KEY uk_active_doc (active_doc_key),
  KEY idx_status_type (status, knowledge_type),
  KEY idx_collection_status (milvus_collection, status),
  KEY idx_expire (expire_at),
  KEY idx_uploaded_by (uploaded_by),
  CONSTRAINT ck_km_type   CHECK (knowledge_type IN ('产品说明','政策法规','FAQ','操作指南','市场研报')),
  CONSTRAINT ck_km_coll   CHECK (milvus_collection IN ('fin_faq_collection','fin_product_collection','fin_policy_collection')),
  CONSTRAINT ck_km_status CHECK (status IN ('有效','过期','草稿')),
  CONSTRAINT ck_km_scope  CHECK (access_scope IN ('公开','内部'))
) ENGINE = InnoDB COMMENT = '金融知识元数据表';

-- =====================================================================
-- RBAC 4 张表（2026-12-04 开发者定：建表，放业务库，见决策记录 OQ-34）
-- 来源：后端基项目的 RBAC 模型，表名改为与 sys_user 一致的单数形式；
--       基项目的 sys_users 并入需求的 sys_user，不另建。
-- 授权的数据来源是这 4 张表；config_data/permissions.yaml 只作为初始数据（种子）。
-- sys_user.employee_role 保留为岗位字段（对象级范围、NL2SQL、展示用），
-- 与内置角色一一对应，一致性由服务层保证、由 03_integrity_check.sql 巡检。
-- =====================================================================

-- ---------------------------------------------------------------------
-- 表11 sys_role 角色表
-- ---------------------------------------------------------------------
CREATE TABLE sys_role (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  code        VARCHAR(32)  NOT NULL COMMENT '角色编码，程序使用，唯一：customer/advisor/manager/risk_officer/admin',
  name        VARCHAR(50)  NOT NULL COMMENT '角色名称；内置员工角色的名称与 sys_user.employee_role 取值相同',
  is_builtin  TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '1=系统内置，不能删除或停用',
  status      VARCHAR(8)   NOT NULL DEFAULT '启用' COMMENT '启用/停用；停用后该角色的权限不再生效',
  remark      VARCHAR(255) NULL COMMENT '备注',
  create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_role_code (code),
  CONSTRAINT ck_role_status  CHECK (status IN ('启用', '停用')),
  CONSTRAINT ck_role_builtin CHECK (is_builtin = 0 OR status = '启用')
) ENGINE = InnoDB COMMENT = '角色表';

-- ---------------------------------------------------------------------
-- 表12 sys_permission 权限表：一行一个权限码，授权函数比对的就是 code
-- ---------------------------------------------------------------------
CREATE TABLE sys_permission (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  code        VARCHAR(64)  NOT NULL COMMENT '权限码，唯一，如 order.purchase',
  name        VARCHAR(50)  NOT NULL COMMENT '权限名称',
  module      VARCHAR(50)  NOT NULL COMMENT '所属模块，只用于分组展示',
  create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_permission_code (code),
  KEY idx_module (module)
) ENGINE = InnoDB COMMENT = '权限表';

-- ---------------------------------------------------------------------
-- 表13 sys_user_role 用户与角色关联：解除绑定时物理删除本行（app_rw 对本表有 DELETE 权限）
-- ---------------------------------------------------------------------
CREATE TABLE sys_user_role (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id     BIGINT UNSIGNED NOT NULL COMMENT '用户ID（逻辑外键 sys_user.id）',
  role_id     BIGINT UNSIGNED NOT NULL COMMENT '角色ID（逻辑外键 sys_role.id）',
  granted_by  BIGINT UNSIGNED NULL COMMENT '授予人；种子数据为空',
  create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_user_role (user_id, role_id),
  KEY idx_role (role_id)
) ENGINE = InnoDB COMMENT = '用户角色关联表';

-- ---------------------------------------------------------------------
-- 表14 sys_role_permission 角色与权限关联：解除授权时物理删除本行
-- ---------------------------------------------------------------------
CREATE TABLE sys_role_permission (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  role_id       BIGINT UNSIGNED NOT NULL COMMENT '角色ID（逻辑外键 sys_role.id）',
  permission_id BIGINT UNSIGNED NOT NULL COMMENT '权限ID（逻辑外键 sys_permission.id）',
  granted_by    BIGINT UNSIGNED NULL COMMENT '授予人；种子数据为空',
  create_time   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_role_permission (role_id, permission_id),
  KEY idx_permission (permission_id)
) ENGINE = InnoDB COMMENT = '角色权限关联表';

-- 人工客服请求；不设物理外键。
CREATE TABLE customer_handoff (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id VARCHAR(64) NOT NULL,
  turn_no INT UNSIGNED NOT NULL,
  requester_id BIGINT UNSIGNED NOT NULL,
  customer_id BIGINT UNSIGNED NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT '待处理',
  create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  update_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_handoff_session_turn (session_id, turn_no),
  KEY idx_handoff_customer_time (customer_id, create_time),
  KEY idx_handoff_status_time (status, create_time),
  CONSTRAINT ck_handoff_status CHECK (status IN ('待处理','处理中','已完成','已取消'))
) ENGINE=InnoDB COMMENT='客户人工服务转接请求';
