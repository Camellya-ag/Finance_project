# AGENTS.md — XX科技·智能财富管家

教学演示用的金融智能客服与理财管家系统：5 个 AI Agent（客服、投顾、风控、数据分析、业务操作），RAG、GraphRAG、NL2SQL、NL2API、三层记忆与置信度、风控规则与事件总线，Vue 前端。给开发者的所有文字、提交信息、代码注释一律用**简体中文**。

## 仓库与环境

- 仓库 `D:\document\jingrong`，GitHub `Camellya-ag/Finance_project`（公开）。主分支 `main`，阶段标签 `day-01` 至 `day-09`。不要强推，不要改写历史。推送偶尔报 GitHub TLS 错误，稍等重试。
- 后端 `backend/`：FastAPI + Python 3.12，SQLAlchemy 2.0 async（asyncmy），LangChain + LangGraph，pytest + pytest-asyncio，ruff。虚拟环境 `backend/.venv/Scripts/python.exe`（裸 `python` 是 Windows Store 存根）。端口 **8010**（8000 被 Milvus Attu 占用）。
- 前端 `frontweb/`：Vue 3 + Vite + Element Plus + ECharts，Vite 把 `/api` 代理到 8010，端口 **5173**。
- 数据：本机 MySQL 8.0.27（127.0.0.1:3306，**不在 Docker**），业务库 `wealth` 15 张表，只读库 `wealth_ro` 8 个视图。Docker 里已在运行 Redis 6379、Milvus 19530（含 MinIO）、Neo4j 7687；`docker-compose.yml` 只给干净机器用。
- 凭证都在仓库根的 `.env`（不提交，不打印）。应用账号 `app_rw`（SELECT、INSERT、UPDATE，除两张 RBAC 关联表外没有 DELETE）和 `nl2sql_ro`（只读）；`MYSQL_ADMIN_USER/PASSWORD` 是管理账号，只在开发者明确要求时使用。
- 外部模型：DeepSeek 主模型、百炼千问备用模型与 Embedding（`DASHSCOPE_API_KEY`）。

## 常用命令

```bash
# 后端（在 backend/ 下）
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8010 --no-access-log
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider            # 全量约 19 分钟
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider tests/rag   # 按目录跑
.venv/Scripts/python.exe -m ruff check .
.venv/Scripts/python.exe scripts/check_env.py                         # 启动自检

# 前端（在 frontweb/ 下）
npx vite --host 127.0.0.1 --port 5173 --strictPort    # 依赖变了加 --force 重建缓存
npm test
npm run build
```

- 测试账号见 `backend/README.md`、`frontweb/README.md`，口令都是 `Test@1234`；另有内部员工 `analyst_zhao`。
- 评测与验收脚本：`backend/scripts/eval_customer.py`（客服）、`eval_nl2sql.py`、`eval_operator.py`（NL2API）、`compare_graphrag.py`、`compare_hybrid.py`（检索三档对比）、`scripts/acceptance/`（FR-804 旅程、性能 P90、知识库实测、待清理数据清单）。

## 文档（先读）

| 文档 | 内容 |
| --- | --- |
| `input/需求文档.html` | 原始需求（验收依据） |
| `output/02-需求分析/需求分析.md`、`决策记录.md` | 需求条目 FR/NFR，口径决策 OQ-01 至 OQ-44 |
| `output/03-系统设计/总体架构设计.md`、`表设计.md`、`API接口设计.md` | 架构、15 张表、全部接口契约 |
| `output/04-开发计划/开发计划.md` | D1–D10 任务与完成标准、执行记录 |
| `output/05-验收/` | FR-804 旅程、性能、测试集正确率、知识库实测、混合检索对比、待清理数据清单 |
| `docs/daily/` | 每日纪要（交付物，需求要求至少 5 份，目前 4 份） |
| `docs/个人测试/` | 开发者的个人测试台账 |

设计文档与实现不一致时，以代码和测试为准并回写文档。每做一个决策，当场写进决策记录和对应设计文档。

## 当前进度（2026-12-07）

- D1–D9 完成。最近一次后端全量 1513 通过；其中 6 个混合检索回归已修复，`tests/test_auth.py`、`tests/rag`、`tests/advisor` 共 331 个复测通过。前端 `npm test` 43/43，构建通过。
- D9 之后新增并已合并：推荐接口 `POST /api/product/recommend`；对话工作台（OQ-42，仿 DeepSeek 布局、会话表 `conversation_session` 与会话增删改、调用链路 `GET /api/chat/trace/{trace_id}`、Markdown 安全渲染）；知识检索混合检索（OQ-43，向量加关键词 RRF 融合，百炼重排默认关闭）；个人测试台账修复（OQ-44，本人姓名、工作台、重复回复、风控专员菜单、管理员"用户与角色"页）；可选客户列表 `GET /api/customer/list`（前端 `CustomerSelect` 下拉，画像、图谱、风评、投顾四处）。
- 专用测试账号（都挂在 `advisor_li` 名下）：旅程甲 239467、旅程乙 239468（后端旅程脚本用），演示甲 239469、演示乙 239470（前端演示用），测试甲 77445。种子客户 A、B 和 9 个边界客户只读。

## 待办

1. 客户下拉框与 `GET /api/customer/list` 在浏览器里联调：顾问、风控专员在画像、图谱、风评、投顾四个页面远程搜索和选择；客户本人不显示下拉；内部员工 403 时静默退回手输。
2. D10 交付：README 定稿与一键启动说明（评审机要先装 MySQL 8.0）、前端 `dist/`、导出 Swagger 并与 API 设计核对、需求与表设计文档定稿、答辩 PPT、演示录屏、开发计划第八节、第 5 份纪要。演示乙要触发一条高风险规则，投顾页才会出现红色风控提示。
3. 还没实测：8010 上"同一幂等键 10 个并发申购只 1 条流水"（集成测试已覆盖）、用测试客户造记忆验证手动重算和过期。
4. 验收数据清理：开发者定"留到演示后"。届时先跑 `backend/scripts/acceptance/list_journey_data.py` 刷新 `output/05-验收/待清理数据清单.md`，给开发者确认后用管理账号清理。
5. 遗留（开发者定不修或待定）：份额确认前查持仓为空、客服持仓意图偶尔落到兜底、风控处置确认偶尔要点两次、可疑意图跳过第 3 次不再补、RW-008 语义、确认预警的重复通知、长编号被掩码、`product.query` 权限码、转账收款人姓名明文发给 LLM、`PlaceholderMasker.restore` 兼容缺尖括号的占位符、LLM 流式 span 跨 `yield` 的层级问题。

## 必须遵守的口径

- 五个安全判定各只有一处，框架不复制：适当性只在 `SuitabilityService`（推荐和下单都调它，图谱 `SUITABLE_FOR` 只展示不过滤）；授权只在 `core/security/policy.authorize`；SQL 校验只在 `sql_guard`/`aggregate_guard`；二次确认与幂等只在 `OrderService`；脱敏只在 `core/mask.py`。改这几处要逐行自审并补测试。
- 授权只认 Token 里的身份，请求体里的 `customer_id` 只是待核对象（NFR-11、NFR-12）。适当性验收用需求口径（OQ-01）。
- 5 个 Agent 都用 LangGraph 编排，LLM、Embedding、切块、检索器、工具用 LangChain 组件；不引入 `langchain-milvus`、`langchain-neo4j`（OQ-39）。
- 不设物理外键：引用列建索引、服务层校验，`backend/sql/03_integrity_check.sql` 巡检 33 项全为 0。
- 角色：客户加 5 个员工角色（理财顾问、客户经理、风控专员、管理员、内部员工/经营分析）。内部员工只能查聚合统计（OQ-38）。权限码以数据库为准（运行时不读 `permissions.yaml`）。
- 前端：Mock 已删除，只对接真实后端（OQ-36）；Element Plus 有组件的一律用组件（OQ-37）；毛玻璃风格与"减弱透明"开关（OQ-40）；模型输出只经 `src/utils/markdown.js` 的 `renderMarkdown()`（markdown-it 关 HTML 加 DOMPurify）后才能进 `v-html`，其他地方不用 `v-html`（OQ-42）；金额按字符串原样显示。
- 调用链路只给本人看，写入前整体脱敏，不含系统提示词原文和 token 原文（OQ-42）。
- 需求裁剪按需求分析 4.4，不再扩范围。

## 安全与数据约束

- 不提交 `.env`、`.env.local`、`.claude/settings.local.json`；不打印密码、密钥、令牌。
- 本机 3306 上不随意做 DDL、不删表；确需 DDL 时写迁移脚本（`backend/sql/migrations/`，带回滚语句），先给开发者看，同意后用管理账号执行。测试需要临时库用 3399 端口的一次性实例。不启动、停止或重建开发者的 Docker 容器。
- 会改真实数据的测试（风评提交、下单、确认、预警处置、知识库上传删除）只用上面的专用测试账号，不用种子客户；测完登记到待清理清单。
- Milvus 里正式集合是 `fin_faq_collection`、`fin_policy_collection`、`fin_product_collection`，其他集合属于别的项目，一律不碰；`tests/rag` 会建 `t_d2_` 前缀的临时集合并在测完删除。
- 优先复用已在运行的 8010 和 5173；改了代码要生效就重启原进程，不另开端口。必须另开时用完立即结束，后台 Vite 结束后按 PID 核实子进程。
- 测试适度：平时只跑改动涉及的测试目录；全量 pytest 只在阶段收尾或改到全局共享代码（`app/core/`、`app/model/`、`app/ai/agents/base.py`、`app/ai/workflows/base_graph.py`、`tests/conftest.py`）时跑。偶发的 SAVEPOINT 报错只单独重跑那几个用例。权限组合用参数化表；测试只断言自己造的记录（库里有保留的测试数据）。
- 提交信息用 Conventional Commits 中文格式。

## 已知坑

- Windows 终端里 curl 带中文请求体会乱码，用 Python 脚本或 UTF-8 文件发请求；终端输出中文显示为乱码属正常。
- 浏览器会把登录名自动填成 `academic01`，先清空或直接点快捷登录；窗口窄于 768 会触发窄屏布局。
- Vite 改了依赖后要用 `--force` 重启，否则可能出现依赖 504（"Outdated Optimize Dep"），页面空白。
- `scripts/seed_data.py` 重跑时，样例和边界客户的风评日期按当天重算。
- 百炼重排在本机网络下经常超过 1 秒超时，所以默认关闭（`app/ai/rag/retrieval/config.py` 的 `RERANK_ENABLED`）。
