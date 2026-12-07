-- 2026-12-07 对话工作台会话表（OQ-42）。执行前须经开发者同意。
-- 新库已在 01_schema.sql 中建表，无需运行本迁移。
USE wealth;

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

-- 会话归属和业务属性取最早归档行；标题取最早用户消息，缺失时保留空标题。
INSERT INTO conversation_session
  (session_id, user_id, agent_type, customer_id, title, is_deleted,
   last_message_time, create_time, update_time)
SELECT first_row.session_id, first_row.user_id, first_row.agent_type, first_row.customer_id,
       COALESCE(LEFT(first_user.content, 30), ''), 0,
       times.last_message_time, first_row.create_time, first_row.create_time
  FROM conversation_archive first_row
  JOIN (SELECT session_id, MIN(id) AS first_id, MAX(create_time) AS last_message_time
          FROM conversation_archive GROUP BY session_id) times ON times.first_id = first_row.id
  LEFT JOIN (SELECT session_id, MIN(id) AS first_user_id
               FROM conversation_archive WHERE role = 'user' GROUP BY session_id) users
    ON users.session_id = first_row.session_id
  LEFT JOIN conversation_archive first_user ON first_user.id = users.first_user_id;

-- 回滚会删除会话表及其全部会话状态，不影响会话归档。执行前需确认。
-- DROP TABLE conversation_session;
