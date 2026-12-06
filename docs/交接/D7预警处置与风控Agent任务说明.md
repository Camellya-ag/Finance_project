任务：D7 后半段之一——预警列表、详情、处置、模拟报送接口，以及风控 Agent（第 5 个 Agent）。涉及预警处置和授权，属于安全相关代码，主会话合并前逐行审查。所有回复、注释和提交信息用简体中文。

## 先读
- `output/04-开发计划/开发计划.md` D7 一节（完成标准）。
- `output/02-需求分析/需求分析.md` 5.7（FR-603 至 FR-605）；`output/02-需求分析/决策记录.md` OQ-17（报送只做"模拟报送"）、OQ-20（风控专员一步处置到已确认或已排除）、OQ-39（Agent 用 LangGraph）。
- `output/03-系统设计/API接口设计.md` 2.2（`agent_type=risk` 只走统一入口，角色为风、管；风控专有字段 `alerts`、`handled`）、2.8（预警列表、详情、处置的请求与返回，action 四种，状态只能前进）、第三节权限总表（预警查询风、管；处置、模拟报送只有风）。
- `output/03-系统设计/表设计.md` 3.7（预警表，含 D7 实现时定的落库格式）、3.8（可疑交易上报工单）。
- `output/03-系统设计/总体架构设计.md` 3.2（Agent 能力上限）、末段"图的实现细节"与"各 Agent 的子图"、4.5、4.12 末段"适配层"。
- 现有代码：`app/service/risk_engine.py`、`app/api/risk.py`（已有 `/api/risk/monitor`）、`app/model/entities.py` 的 `FinRiskAlert`、`app/service/workorder.py` 与 `workorder_states.py`（工单状态机）、`app/service/events.py`（`publish_event`）、`app/core/security/policy.py`（唯一授权入口）、`app/ai/agents/base.py` 与 `app/ai/workflows/base_graph.py`（子图扩展点 `build_handler_graph()`）、`app/ai/agents/analyst.py` 与 `app/ai/workflows/analyst_graph.py`（同类写法）、`app/ai/agents/registry.py`（risk 现在"尚未上线"）。

## 要做
1. **预警服务**：新建 `app/service/alert.py`：
   - 列表：按 `level`（blue/yellow/red）、`status`、`source`（规则命中/可疑意图）、`customer_id`、`date_from`、`date_to` 筛选，默认按级别从高到低、时间从新到旧，分页；客户信息掩码。
   - 详情：列表字段加 `trigger_detail`、`history_hits`、关联交易（掩码）、关联工单、`rule_version`、处置记录；文案统一用"待核查线索"（OQ-17）。
   - 处置：`start`（未处理→处理中，关联工单 待处理→处理中）、`confirm` / `dismiss`（未处理或处理中→已确认/已排除，`handle_result` 必填，关联工单进入待审核）、`report`（只能在已确认之后，报送状态 未上报→模拟报送）。状态只能前进，非法操作 400 且状态不变。处置后从 Redis `risk:alert:pending` 移除，提交后发布 `work_order_change`。可疑意图来源的预警没有关联工单，确认或排除时不动工单。工单的状态变化复用 `workorder_states` 的迁移规则，不另写一套。
   - 用条件更新防并发（`UPDATE ... WHERE id=? AND status=?`，影响 0 行返回 400）。
2. **接口**：在 `app/api/risk.py` 增加 `GET /api/risk/alerts`、`GET /api/risk/alert/{alert_id}`、`PUT /api/risk/alert/{alert_id}/handle`，权限码 `alert.view`、`alert.handle`、`alert.report` 都已存在；对象级仍走 `authorize`。
3. **风控 Agent**：新建 `app/ai/agents/risk.py`、`app/ai/workflows/risk_graph.py`、`app/ai/prompts/risk.py`，按骨架 `build_handler_graph()` 挂子图。意图：查预警（按级别、状态、客户等条件查列表或某条详情）、处置预警、可疑上报（对已确认的预警做模拟报送）。LLM 用 `ctx.llm.chat_model()` 加 LCEL，意图分类用 JSON 模式；处置和上报要求用户给出预警编号，没给就追问。能力上限登记 `chat.risk`、`alert.view`、`alert.handle`、`alert.report`；管理员能进风控对话但只能查看（角色没有处置权限，授权自然拒绝）。处置调用上面的预警服务，不在图里另写状态判断。回复简短，结构化结果放专有字段 `alerts`（列表或详情）、`handled`（处置结果）。在 `registry.py` 把 risk 登记为已上线（只改这一处）。
4. **接上业务操作的可疑上报**：`app/ai/workflows/operator/nodes.py` 里 `_exec_suspicious` 现在回复"风控模块上线后可用"，改成调用预警服务的 `report`（只有风控专员能过授权）；同时更新 `tests/operator/` 里对应的用例。

## 只改这些文件
新建 `app/service/alert.py`、`app/ai/agents/risk.py`、`app/ai/workflows/risk_graph.py`、`app/ai/prompts/risk.py`、`tests/risk/test_alert_*.py`、`tests/risk/test_risk_agent.py`；修改 `app/api/risk.py`、`app/ai/agents/registry.py`（一处）、`app/ai/workflows/operator/nodes.py`（只改 `_exec_suspicious`）、`tests/operator/` 中可疑上报相关的用例、`tests/chat/test_chat_api.py` 里断言 risk"尚未上线"的那一处（如果有）。另一个子会话同时在改 `app/service/events.py`、新建 `app/service/notifications.py` 与 `app/api/notification.py`、`app/main.py`、`app/router_registry.py`、`app/ai/workflows/customer_graph.py`、`app/ai/workflows/advisor_graph.py`，不要碰这些文件。其他文件也不改（尤其 `model/`、`core/`、`sql/`、`permissions.yaml`、`risk_engine.py`、`rules/`）；需要改时写进报告。

## 测试（适度测试：开发中只跑 `tests/risk`、`tests/operator`，全量 pytest 只在提交前跑一次；偶发的 SAVEPOINT 报错只单独重跑那几个用例；权限组合用参数化表，不写重复用例）
- 处置状态机：合法迁移各 1 个，非法迁移（已确认后再 dismiss、未确认就 report 等）参数化；关联工单状态随之变化；可疑意图预警不动工单；并发条件更新影响 0 行返回 400。
- 权限：风控能查和处置；管理员能查不能处置、不能报送；顾问、经理、客户、内部员工都 403（参数化）。
- 风控 Agent：查预警、处置、可疑上报三个分支各 1 个；缺预警编号时追问；管理员在对话里说"确认这条预警"被拒。
- 开发计划 D7 完成标准之一："经 `/api/risk/monitor` 端到端 10 笔交易命中与预期一致"——写一个参数化用例，10 笔交易覆盖命中和不命中、蓝黄红三级。
- 业务操作的可疑上报：风控专员报送成功、其他角色 rejected 403。
- ruff 无问题。

## 环境与禁止
- 在你的 worktree 里工作，开工先 `git merge --ff-only main`。用主检出的虚拟环境 `D:/document/jingrong/backend/.venv/Scripts/python.exe`，在 worktree 的 `backend/` 下运行，设 `WEALTH_ENV_FILE=D:/document/jingrong/.env`，不要打印 .env 的值。
- 严禁：启动任何 uvicorn 或 Vite 进程（后端 8010 由主会话管）；在 3306 上做 DDL 或测试事务外写数据；跑种子或导入脚本；改 Docker；在系统临时目录根下运行脚本。真实 LLM 最多调用几次做冒烟。

## 提交与报告
在你的分支上提交，Conventional Commits 中文信息，结尾一行 `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`。不推送、不合并、不建 PR。交接报告（简短，中文）：分支与提交号；文件清单；风控子图的节点与条件边；测试数（全量通过数、新增数）与 ruff；设计文档里没写、你自行定下的细节（单列一节）；需要主会话改的共享文件；确认没有启动任何进程。
