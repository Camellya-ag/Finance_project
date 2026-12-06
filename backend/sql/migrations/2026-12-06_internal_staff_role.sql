-- 2026-12-06 内部员工（经营分析）角色（OQ-38）：sys_user.employee_role 增加取值"内部员工"。
-- 开发者 2026-12-06 同意在本机库执行；用管理账号（MYSQL_ADMIN_USER）在 wealth 库执行。
-- 只改 ck_user_kind 一个约束，不动数据；01_schema.sql 已同步，新建库不需要再跑本文件。

-- ---------- 执行 ----------
ALTER TABLE sys_user
  DROP CHECK ck_user_kind,
  ADD CONSTRAINT ck_user_kind CHECK (
    -- 每个 IN 前都加 IS NOT NULL：NULL IN (...) 结果为 NULL，CHECK 会把 NULL 当作通过
    (user_type = 'EMPLOYEE' AND employee_role IS NOT NULL
       AND employee_role IN ('理财顾问', '风控专员', '客户经理', '管理员', '内部员工') AND customer_level IS NULL)
    OR
    (user_type = 'CUSTOMER' AND employee_role IS NULL AND customer_level IS NOT NULL
       AND customer_level IN ('普通', '金卡', '白金', '钻石', '私行'))
  );

-- ---------- 回滚（前提：已没有 employee_role = '内部员工' 的账号，否则先删除这些账号及其角色绑定） ----------
-- ALTER TABLE sys_user
--   DROP CHECK ck_user_kind,
--   ADD CONSTRAINT ck_user_kind CHECK (
--     (user_type = 'EMPLOYEE' AND employee_role IS NOT NULL
--        AND employee_role IN ('理财顾问', '风控专员', '客户经理', '管理员') AND customer_level IS NULL)
--     OR
--     (user_type = 'CUSTOMER' AND employee_role IS NULL AND customer_level IS NOT NULL
--        AND customer_level IN ('普通', '金卡', '白金', '钻石', '私行'))
--   );
