-- =====================================================================
-- 只读库 wealth_ro（NL2SQL 专用视图）与数据库账号
-- 依据：output/03-系统设计/表设计.md 第三节；总体架构设计 4.2、4.3
-- 视图放在独立库里，业务库 wealth 的 SHOW TABLES 只列出表、不含视图（FR-002，现为 14 张，OQ-34）。
-- 视图不含证件号、手机号、邮箱、地址、银行卡、对手方账号与户名、密码、问卷答案、
-- 工单业务内容、标签记忆。
-- ${APP_RW_PASSWORD}、${NL2SQL_RO_PASSWORD} 由初始化脚本用环境变量替换，不写进仓库。
-- =====================================================================

CREATE DATABASE IF NOT EXISTS wealth_ro DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE wealth_ro;

-- 客户（客户统计）。行范围改写依据 customer_id
CREATE OR REPLACE SQL SECURITY DEFINER VIEW v_customer AS
SELECT u.id                                        AS customer_id,
       u.real_name                                 AS customer_name,
       u.gender                                    AS gender,
       TIMESTAMPDIFF(YEAR, u.birth_date, CURDATE()) AS age,
       u.customer_level                            AS customer_level,
       u.status                                    AS account_status,
       u.open_date                                 AS open_date,
       p.risk_level                                AS risk_level,
       p.risk_level_code                           AS risk_level_code,
       p.risk_score                                AS risk_score,
       p.assessment_valid_until                    AS assessment_valid_until,
       p.investment_experience                     AS investment_experience,
       p.occupation                                AS occupation,
       p.annual_income_range                       AS annual_income_range,
       p.total_assets                              AS total_assets,
       p.professional_investor                     AS professional_investor,
       p.advisor_id                                AS advisor_id,
       p.manager_id                                AS manager_id
FROM wealth.sys_user u
LEFT JOIN wealth.fin_customer_profile p ON p.customer_id = u.id
WHERE u.user_type = 'CUSTOMER';

-- 员工（"某顾问名下有多少客户"一类问题）
CREATE OR REPLACE SQL SECURITY DEFINER VIEW v_employee AS
SELECT id            AS employee_id,
       real_name     AS employee_name,
       employee_role AS employee_role,
       status        AS account_status
FROM wealth.sys_user
WHERE user_type = 'EMPLOYEE';

-- 产品（产品统计）
CREATE OR REPLACE SQL SECURITY DEFINER VIEW v_product AS
SELECT id AS product_id, product_code, product_name, product_type, risk_level,
       expected_return, min_amount, term_days, fund_manager, nav, nav_date,
       purchase_fee_rate, redeem_fee_rate, status
FROM wealth.fin_product;

-- 交易（交易查询）。去掉对手方账号、户名和付款户名
CREATE OR REPLACE SQL SECURITY DEFINER VIEW v_transaction AS
SELECT id AS transaction_id, transaction_no, customer_id, product_id, transaction_type,
       direction, fund_channel, amount, shares, nav, fee, status, operator_id,
       counterparty_region, trade_time, confirm_date
FROM wealth.fin_transaction;

-- 持仓（持仓、收益）
CREATE OR REPLACE SQL SECURITY DEFINER VIEW v_holdings AS
SELECT id AS holding_id, customer_id, product_id, shares, cost_amount, current_value,
       profit_loss, profit_ratio, status, first_buy_time, last_trade_time
FROM wealth.fin_holdings;

-- 风评记录（去掉答题详情）
CREATE OR REPLACE SQL SECURITY DEFINER VIEW v_risk_assessment AS
SELECT id AS assessment_id, customer_id, assessment_date, total_score, risk_level,
       risk_level_code, assessor_type, valid_until
FROM wealth.fin_risk_assessment;

-- 预警（只对风控专员、管理员开放，见 nl2sql_whitelist 配置）
CREATE OR REPLACE SQL SECURITY DEFINER VIEW v_risk_alert AS
SELECT id AS alert_id, alert_no, customer_id, alert_source, alert_type, alert_level,
       confidence, trigger_rules, status, report_status, handler_id, create_time, handle_time
FROM wealth.fin_risk_alert;

-- 工单（工单查询）。去掉业务内容与流转记录
CREATE OR REPLACE SQL SECURITY DEFINER VIEW v_work_order AS
SELECT id AS work_order_id, work_order_no, order_type, sub_type, customer_id,
       submitter_id, handler_id, current_node, priority, status, create_time, update_time
FROM wealth.biz_work_order;

-- ---------------------------------------------------------------------
-- 账号：最小权限
--   app_rw     领域服务使用。只对两张 RBAC 关联表有 DELETE，其余表的"删除"都是改状态；无 DDL、无 GRANT
--   nl2sql_ro  只能 SELECT 只读库；连接建立后执行 SET SESSION max_execution_time = 3000
-- ---------------------------------------------------------------------
-- 应用与 MySQL 在同一台机器上（本机 MySQL，不用 Docker），账号只允许本机登录。
-- 'localhost' 匹配 socket/命名管道连接，'127.0.0.1' 匹配 TCP 连接，两个都建。
CREATE USER IF NOT EXISTS 'app_rw'@'localhost'    IDENTIFIED BY '${APP_RW_PASSWORD}';
CREATE USER IF NOT EXISTS 'app_rw'@'127.0.0.1'    IDENTIFIED BY '${APP_RW_PASSWORD}';
CREATE USER IF NOT EXISTS 'nl2sql_ro'@'localhost' IDENTIFIED BY '${NL2SQL_RO_PASSWORD}';
CREATE USER IF NOT EXISTS 'nl2sql_ro'@'127.0.0.1' IDENTIFIED BY '${NL2SQL_RO_PASSWORD}';

GRANT SELECT, INSERT, UPDATE ON wealth.* TO 'app_rw'@'localhost', 'app_rw'@'127.0.0.1';
-- 只有两张 RBAC 关联表允许删除：解除角色绑定、撤销授权就是删掉那一行，其余表仍然只改状态不删除。
GRANT DELETE ON wealth.sys_user_role       TO 'app_rw'@'localhost', 'app_rw'@'127.0.0.1';
GRANT DELETE ON wealth.sys_role_permission TO 'app_rw'@'localhost', 'app_rw'@'127.0.0.1';
GRANT SELECT ON wealth_ro.* TO 'nl2sql_ro'@'localhost', 'nl2sql_ro'@'127.0.0.1';

FLUSH PRIVILEGES;
