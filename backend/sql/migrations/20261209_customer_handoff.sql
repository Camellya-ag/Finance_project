-- 人工转接请求：执行前须由开发者审核并明确同意。
-- 使用管理账号执行；应用账号需要此表的 SELECT、INSERT、UPDATE 权限。
USE wealth;
CREATE TABLE IF NOT EXISTS customer_handoff (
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

-- 回滚（仅在确认不再需要本表及其数据后单独执行，不随正向迁移一起执行）：
-- DROP TABLE customer_handoff;
