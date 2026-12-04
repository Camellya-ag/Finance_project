# Memory Layering Implementation Plan

**Goal:** 按既有项目分层整理记忆模块并保持现有功能。

**Architecture:** API 调用 MemoryService；服务协调摘要和事实抽取，DAO 承担 SQL 和 JSON 持久化；共享规则位于 core，服务内部策略归入 memory 包。

**Tech Stack:** Python、FastAPI、SQLAlchemy、unittest。

**Spec:** `docs/superpowers/specs/2026-11-06-memory-layering-design.md`

## 约束与检查重点

不改变 HTTP、表结构、JSON 格式及事务语义。重点检查用户/会话隔离、去重、摘要版本、失败状态和删除后不可恢复。

## 实施

- [x] 为 JSON 存储接收已抽取事实、去重与隔离添加行为测试，确认新接口尚不存在。
- [x] 将设置与安全规则移入 core；将策略模块归入 service/memory；更新调用和测试路径。
- [x] 将 SQL 操作集中到 dao/memory_dao.py，在 service 中执行设置规范化和业务规则；事务仍由服务控制。
- [x] 将 JSON 文件操作移入 dao/json_fact_store.py，由服务适配器执行抽取并交给存储；维持初始化和现有适配器接口。
- [x] 执行记忆单元、SQLite 集成和 HTTP 测试，检查导入及变更。
