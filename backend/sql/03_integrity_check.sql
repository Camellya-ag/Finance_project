-- =====================================================================
-- 逻辑外键巡检：业务库不建物理外键，本脚本找出引用不到目标行、或引用了错误类型用户的数据。
-- 依据：output/03-系统设计/表设计.md 第二节"逻辑外键"
-- 用法：种子数据导入后、每次集成测试后执行。每行 bad_rows 都应为 0。
-- =====================================================================
USE wealth;

SELECT 'fin_customer_profile.customer_id → 客户' AS relation, COUNT(*) AS bad_rows
  FROM fin_customer_profile c LEFT JOIN sys_user u ON u.id = c.customer_id AND u.user_type = 'CUSTOMER'
 WHERE u.id IS NULL
UNION ALL
SELECT 'fin_customer_profile.advisor_id → 理财顾问', COUNT(*)
  FROM fin_customer_profile c LEFT JOIN sys_user u ON u.id = c.advisor_id AND u.employee_role = '理财顾问'
 WHERE c.advisor_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'fin_customer_profile.manager_id → 客户经理', COUNT(*)
  FROM fin_customer_profile c LEFT JOIN sys_user u ON u.id = c.manager_id AND u.employee_role = '客户经理'
 WHERE c.manager_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'fin_transaction.customer_id → 客户', COUNT(*)
  FROM fin_transaction c LEFT JOIN sys_user u ON u.id = c.customer_id AND u.user_type = 'CUSTOMER'
 WHERE u.id IS NULL
UNION ALL
SELECT 'fin_transaction.product_id → 产品', COUNT(*)
  FROM fin_transaction c LEFT JOIN fin_product p ON p.id = c.product_id
 WHERE c.product_id IS NOT NULL AND p.id IS NULL
UNION ALL
SELECT 'fin_transaction.operator_id → 员工', COUNT(*)
  FROM fin_transaction c LEFT JOIN sys_user u ON u.id = c.operator_id AND u.user_type = 'EMPLOYEE'
 WHERE c.operator_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'fin_holdings.customer_id → 客户', COUNT(*)
  FROM fin_holdings c LEFT JOIN sys_user u ON u.id = c.customer_id AND u.user_type = 'CUSTOMER'
 WHERE u.id IS NULL
UNION ALL
SELECT 'fin_holdings.product_id → 产品', COUNT(*)
  FROM fin_holdings c LEFT JOIN fin_product p ON p.id = c.product_id
 WHERE p.id IS NULL
UNION ALL
SELECT 'fin_risk_assessment.customer_id → 客户', COUNT(*)
  FROM fin_risk_assessment c LEFT JOIN sys_user u ON u.id = c.customer_id AND u.user_type = 'CUSTOMER'
 WHERE u.id IS NULL
UNION ALL
SELECT 'fin_risk_assessment.operator_id → 员工', COUNT(*)
  FROM fin_risk_assessment c LEFT JOIN sys_user u ON u.id = c.operator_id AND u.user_type = 'EMPLOYEE'
 WHERE c.operator_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'fin_risk_alert.customer_id → 客户', COUNT(*)
  FROM fin_risk_alert c LEFT JOIN sys_user u ON u.id = c.customer_id AND u.user_type = 'CUSTOMER'
 WHERE u.id IS NULL
UNION ALL
SELECT 'fin_risk_alert.handler_id → 风控专员', COUNT(*)
  FROM fin_risk_alert c LEFT JOIN sys_user u ON u.id = c.handler_id AND u.employee_role = '风控专员'
 WHERE c.handler_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'fin_risk_alert.transaction_ids[*] → 交易', COUNT(*)
  FROM fin_risk_alert a
  JOIN JSON_TABLE(a.transaction_ids, '$[*]' COLUMNS (tid BIGINT UNSIGNED PATH '$')) j
  LEFT JOIN fin_transaction t ON t.id = j.tid
 WHERE t.id IS NULL
UNION ALL
SELECT 'biz_work_order.customer_id → 客户', COUNT(*)
  FROM biz_work_order c LEFT JOIN sys_user u ON u.id = c.customer_id AND u.user_type = 'CUSTOMER'
 WHERE u.id IS NULL
UNION ALL
SELECT 'biz_work_order.submitter_id → 用户', COUNT(*)
  FROM biz_work_order c LEFT JOIN sys_user u ON u.id = c.submitter_id
 WHERE u.id IS NULL
UNION ALL
SELECT 'biz_work_order.handler_id → 员工', COUNT(*)
  FROM biz_work_order c LEFT JOIN sys_user u ON u.id = c.handler_id AND u.user_type = 'EMPLOYEE'
 WHERE c.handler_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'biz_work_order.reviewer_id → 管理员', COUNT(*)
  FROM biz_work_order c LEFT JOIN sys_user u ON u.id = c.reviewer_id AND u.employee_role = '管理员'
 WHERE c.reviewer_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'biz_work_order.alert_id → 预警', COUNT(*)
  FROM biz_work_order c LEFT JOIN fin_risk_alert a ON a.id = c.alert_id
 WHERE c.alert_id IS NOT NULL AND a.id IS NULL
UNION ALL
SELECT 'biz_work_order.transaction_id → 交易', COUNT(*)
  FROM biz_work_order c LEFT JOIN fin_transaction t ON t.id = c.transaction_id
 WHERE c.transaction_id IS NOT NULL AND t.id IS NULL
UNION ALL
SELECT 'conversation_session.user_id → 用户', COUNT(*)
  FROM conversation_session c LEFT JOIN sys_user u ON u.id = c.user_id
 WHERE u.id IS NULL
UNION ALL
SELECT 'conversation_session.customer_id → 客户', COUNT(*)
  FROM conversation_session c LEFT JOIN sys_user u ON u.id = c.customer_id AND u.user_type = 'CUSTOMER'
 WHERE c.customer_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'conversation_archive.session_id → 会话', COUNT(*)
  FROM conversation_archive c LEFT JOIN conversation_session s ON s.session_id = c.session_id
 WHERE s.id IS NULL
UNION ALL
SELECT 'conversation_archive.user_id → 用户', COUNT(*)
  FROM conversation_archive c LEFT JOIN sys_user u ON u.id = c.user_id
 WHERE u.id IS NULL
UNION ALL
SELECT 'conversation_archive.customer_id → 客户', COUNT(*)
  FROM conversation_archive c LEFT JOIN sys_user u ON u.id = c.customer_id AND u.user_type = 'CUSTOMER'
 WHERE c.customer_id IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'fin_knowledge_meta.uploaded_by → 员工', COUNT(*)
  FROM fin_knowledge_meta c LEFT JOIN sys_user u ON u.id = c.uploaded_by AND u.user_type = 'EMPLOYEE'
 WHERE c.uploaded_by IS NOT NULL AND u.id IS NULL
-- ---- RBAC 4 张表（OQ-34）----
UNION ALL
SELECT 'sys_user_role.user_id → 用户', COUNT(*)
  FROM sys_user_role c LEFT JOIN sys_user u ON u.id = c.user_id
 WHERE u.id IS NULL
UNION ALL
SELECT 'sys_user_role.role_id → 角色', COUNT(*)
  FROM sys_user_role c LEFT JOIN sys_role r ON r.id = c.role_id
 WHERE r.id IS NULL
UNION ALL
SELECT 'sys_user_role.granted_by → 用户', COUNT(*)
  FROM sys_user_role c LEFT JOIN sys_user u ON u.id = c.granted_by
 WHERE c.granted_by IS NOT NULL AND u.id IS NULL
UNION ALL
SELECT 'sys_role_permission.role_id → 角色', COUNT(*)
  FROM sys_role_permission c LEFT JOIN sys_role r ON r.id = c.role_id
 WHERE r.id IS NULL
UNION ALL
SELECT 'sys_role_permission.permission_id → 权限', COUNT(*)
  FROM sys_role_permission c LEFT JOIN sys_permission p ON p.id = c.permission_id
 WHERE p.id IS NULL
UNION ALL
SELECT 'sys_role_permission.granted_by → 用户', COUNT(*)
  FROM sys_role_permission c LEFT JOIN sys_user u ON u.id = c.granted_by
 WHERE c.granted_by IS NOT NULL AND u.id IS NULL
-- 岗位与内置角色一致：每个员工都绑定了与 employee_role 同名的内置角色；每个客户都绑定了 customer 角色
UNION ALL
SELECT '员工岗位 ↔ 内置角色', COUNT(*)
  FROM sys_user u
 WHERE u.user_type = 'EMPLOYEE'
   AND NOT EXISTS (SELECT 1 FROM sys_user_role ur JOIN sys_role r ON r.id = ur.role_id
                    WHERE ur.user_id = u.id AND r.is_builtin = 1 AND r.name = u.employee_role)
UNION ALL
SELECT '客户 ↔ customer 角色', COUNT(*)
  FROM sys_user u
 WHERE u.user_type = 'CUSTOMER'
   AND NOT EXISTS (SELECT 1 FROM sys_user_role ur JOIN sys_role r ON r.id = ur.role_id
                    WHERE ur.user_id = u.id AND r.code = 'customer');
