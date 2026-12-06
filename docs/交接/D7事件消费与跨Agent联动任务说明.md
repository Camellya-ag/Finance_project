任务：D7 后半段之二——事件总线消费端、员工通知，以及跨 Agent 联动（风控→投顾提示、客服可疑意图→风控）。所有回复、注释和提交信息用简体中文。

## 先读
- `output/04-开发计划/开发计划.md` D7 一节，完成标准里的三条由你负责："停掉订阅端后产生的预警在重启后补收且只处理一次""客户 B 红色预警后投顾推荐带提示""客服第 3 次询问后风控能查到记录，第 2 次时查不到"。
- `output/02-需求分析/需求分析.md` FR-604、FR-803；`output/02-需求分析/决策记录.md` OQ-09（6 类事件）、OQ-30（同一会话第 3 次询问转账限额、拆分转账或规避大额报告时发布 `suspicious_intent`）。
- `output/03-系统设计/总体架构设计.md` 4.6 事件总线与补偿（"库为准，总线为通知"；订阅前先扫库补偿；`consumed:{consumer}:{event_key}` SETNX、TTL 8 天；失败不写去重键；发布者与消费者表；跨 Agent 场景的正确性不依赖事件）、4.8 推荐流水线。
- `output/03-系统设计/API接口设计.md` 2.12 通知（`GET /api/notifications`，`since` 参数，返回字段）、第六节事件载荷、2.2 投顾专有字段 `risk_alert_notice`。
- `output/03-系统设计/表设计.md` 3.7（可疑意图记录：级别固定"低"、置信度 0.40、`trigger_rules` 为空数组、不生成工单、不计入同类历史）、第八节 Redis 键（`notify:{user_id}` 保留最近 100 条、7 天；`consumed:*`；`session:{id}:meta` 里的可疑意图计数）。
- 现有代码：`app/service/events.py`（发布端已有，消费端在这里补）、`app/model/events.py`（载荷与 `event_key()`）、`app/service/risk_engine.py`（`RiskEngine`，看它怎么写预警；可疑意图记录可以在这里加一个方法，或在你新建的模块里写，二选一写清理由）、`app/ai/workflows/customer_graph.py`（客服子图）、`app/ai/workflows/advisor_graph.py`（投顾推荐节点，`risk_alert_notice` 现在恒为空）、`app/ai/memory/short_term.py`（会话元数据）、`app/main.py`（lifespan）。

## 要做
1. **消费端**：在 `app/service/events.py` 补订阅、去重、补偿：一个后台任务订阅 `event:risk_alert`、`event:suspicious_intent`、`event:work_order_change`、`event:large_transaction`；去重用 `consumed:{consumer}:{event_key}` SETNX（TTL 8 天），处理失败不写去重键；启动时先按库补偿（近 7 天未处理的预警给相关员工补通知，用去重键保证只处理一次），再开始订阅。`large_transaction` 的消费动作是调用幂等的 `RiskEngine.monitor`（已监测过就什么都不做）。在 `app/main.py` 的 lifespan 里启动和关闭这个后台任务（只加这几行），可用配置开关关闭（测试环境默认关）。
2. **通知**：新建 `app/service/notifications.py`（写 `notify:{user_id}`，LPUSH 加 LTRIM 保留 100 条、TTL 7 天）和 `app/api/notification.py`（`GET /api/notifications`，权限码 `notification.view` 已存在，只读本人，支持 `since`）；在 `app/router_registry.py` 加一行注册。通知内容按 API 2.12：`{type, title, customer（掩码）, ref_id, create_time}`。接收人：`risk_alert` 发给负责该客户的理财顾问和风控专员；`suspicious_intent` 发给风控专员；`work_order_change` 发给工单的处理人和提交人。
3. **风控→投顾**：投顾推荐节点在生成推荐时直接查该客户是否有未结案（未处理或处理中）的规则命中预警；有红色预警时 `risk_alert_notice` 填提示（如"该客户存在未结案的红色风控预警（编号 …），推荐仅供参考"），并在回复正文里带上这句；不改推荐流水线和适当性（`recommendation.recommend`、`SuitabilityService` 不动），"降低高风险产品排序"如果要做，只在 `advisor_graph.py` 里对结果排序做调整并写清理由，不改 `ranking.py`。正确性不依赖事件。
4. **客服→风控**：客服子图在会话元数据里计数：同一会话内询问"转账限额、拆分转账、规避大额报告"这类话题（用关键词或意图判断，写清规则），第 3 次时先写一条可疑意图记录（`fin_risk_alert`，`alert_source=可疑意图`，规则见表设计 3.7），提交后发布 `suspicious_intent`；第 1、2 次只计数。这条记录是系统留痕，不经过客服 Agent 的能力上限（架构 4.6）。回复内容照常回答，不向客户透露被记录。

## 只改这些文件
`app/service/events.py`、新建 `app/service/notifications.py`、新建 `app/api/notification.py`、`app/main.py`（lifespan 几行）、`app/router_registry.py`（一行）、`app/ai/workflows/customer_graph.py`、`app/ai/workflows/advisor_graph.py`、`app/service/risk_engine.py`（只在选择"在引擎里加可疑意图方法"时新增一个方法，不改已有逻辑）、`app/core/config/settings.py`（只加订阅开关一个配置项）、新建 `tests/events/`、`tests/chat/` 与 `tests/advisor/` 里与本任务有关的新增测试。另一个子会话同时在改 `app/api/risk.py`、新建 `app/service/alert.py`、`app/ai/agents/risk.py`、`app/ai/workflows/risk_graph.py`、`app/ai/workflows/operator/nodes.py`、`app/ai/agents/registry.py`，不要碰这些文件。其他文件不改；需要改时写进报告。

## 测试（适度测试：开发中只跑 `tests/events`、`tests/chat`、`tests/advisor`、`tests/risk`，全量 pytest 只在提交前跑一次；偶发的 SAVEPOINT 报错只单独重跑那几个用例；不写重复用例）
- 消费：同一事件投递两次只处理一次；处理失败不写去重键、下次补偿时重试；订阅停掉期间产生的预警，重启时经补偿补发通知且只一次。
- 通知：接收人正确；只读本人；`since` 过滤；超过 100 条只保留最近 100 条。
- 风控→投顾：客户有未结案红色预警时推荐带 `risk_alert_notice`，没有时为空；预警处置结案后提示消失。
- 客服→风控：同一会话第 2 次询问后库里查不到可疑意图记录，第 3 次后能查到且只有 1 条；不同会话分开计数；记录的级别、置信度、`trigger_rules` 符合表设计 3.7；不生成工单。
- ruff 无问题。

## 环境与禁止
- 在你的 worktree 里工作，开工先 `git merge --ff-only main`。用主检出的虚拟环境 `D:/document/jingrong/backend/.venv/Scripts/python.exe`，在 worktree 的 `backend/` 下运行，设 `WEALTH_ENV_FILE=D:/document/jingrong/.env`，不要打印 .env 的值。
- 严禁：启动任何 uvicorn 或 Vite 进程（后端 8010 由主会话管）；在 3306 上做 DDL 或测试事务外写数据；跑种子或导入脚本；改 Docker；在系统临时目录根下运行脚本。测试里的订阅后台任务用测试替身或在测试内启动并关闭，不留后台进程。

## 提交与报告
在你的分支上提交，Conventional Commits 中文信息，结尾一行 `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`。不推送、不合并、不建 PR。交接报告（简短，中文）：分支与提交号；文件清单；消费者清单与各自的动作；通知的键与字段；可疑意图的判定规则；测试数（全量通过数、新增数）与 ruff；设计文档里没写、你自行定下的细节（单列一节）；需要主会话改的共享文件；确认没有启动任何进程、没有留后台任务。
