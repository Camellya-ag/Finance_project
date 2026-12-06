任务：D9 之三（前端）——删除前端全部 Mock 代码，在真实后端上走通需求 11.3 的 5 个演示场景，`npm run build` 生成 `dist/`。所有回复、注释和提交信息用简体中文。

## 先读
- `output/04-开发计划/开发计划.md` D9 一节和 5.7 前端安排（D9 行："删除 Mock 代码、`VITE_USE_MOCK` 开关、演示账号和仅 Mock 使用的页面与数据（OQ-36）；工作台的 5 个演示场景走通；`npm run build` 生成 `dist/`"）。
- `output/02-需求分析/决策记录.md` OQ-36（联调后 Mock 不再维护，D9 删除）、OQ-37（Element Plus 有组件的一律用组件）、OQ-40（毛玻璃）；`output/02-需求分析/需求分析.md` FR-807、11.3。
- 前端现状：`frontweb/src/api/index.js`（`USE_MOCK` 分支）、`frontweb/src/api/mock/`、`frontweb/src/api/fixtures.js`、`frontweb/src/data/mock.js`、`frontweb/src/data/auth.js`（Mock JWT）、`frontweb/src/store.js`（`saved.mock`、仅 Mock 可用的免密切换角色）、`frontweb/src/router/index.js`、`frontweb/src/views/LoginView.vue`（快捷登录 `LIVE_ACCOUNTS`）、`frontweb/vite.config.js`、`frontweb/tests/api.test.mjs`。

## 要做
1. **删除 Mock**：删掉 `src/api/mock/`、只给 Mock 用的 fixtures 和数据文件、Mock JWT、`VITE_USE_MOCK` 开关及所有 `USE_MOCK` 分支、只在 Mock 下可用的免密切换角色、只给 Mock 用的页面或组件。先用 grep 列出所有引用再删，真实模式也在用的数据（如常量、枚举、格式化）挪到合适位置保留。删除后 `grep -ri "mock" frontweb/src` 只能剩与 Mock 无关的词。
   - `frontweb/tests/api.test.mjs` 里依赖 Mock 的用例改成不依赖 Mock 的（例如测请求封装、错误处理、SSE 解析），或删掉并在报告里说明；`npm test` 全部通过。
   - 登录页保留 8 个真实测试账号的快捷登录（加内部员工共 9 个，以现有 `LIVE_ACCOUNTS` 为准）。
   - `.env.local` 里的 `VITE_USE_MOCK` 不再起作用；README 或前端说明里提到 Mock 的地方一并改掉（只改 `frontweb/` 下的文档）。
2. **5 个演示场景**（需求 11.3：客户 A 完整旅程、客户 B 风控触发、多 Agent 联动、NL2SQL 查询、GraphRAG 对比纯 RAG）在前端从头到尾走一遍，中途不手工改数据：
   - 场景 1「客户 A 完整旅程」：客户登录、客服咨询产品、建画像与风评、申购 R5 被拦截、申购 R4 并二次确认、查交易与持仓。
   - 场景 2「客户 B 风控触发」：C1 客户申购 R2 被拦截、申购 R1；员工端看到风控预警，风控专员处置、工单流转、管理员审核。
   - 场景 3「多 Agent 联动」：风控预警后顾问在投顾页看到提示；客服里的可疑提问在风控专员处产生通知。
   - 场景 4「NL2SQL 查询」：理财顾问和内部员工在数据分析页提问，结果以表格或图表展示；内部员工查明细被拒。
   - 场景 5「GraphRAG 对比」：投顾页问关系类问题（如"客户 A 持有的产品属于哪些行业"），图谱页看可视化。
   - **账号与数据**（开发者 2026-12-06 定：种子里的客户 A、B 只读，不在上面做会写数据的操作）：场景 1、2 中会写数据的步骤（建画像、风评提交、申购、确认、预警处置、工单）只用两个前端演示专用账号：场景 1 用 `zz_d9_demo_a`（演示甲，照客户 A 的 C4 条件），场景 2 用 `zz_d9_demo_b`（演示乙，照客户 B 的 C1 条件），画像由 advisor_li 建。旅程甲、乙（`zz_d9_journey_a/b`）给后端旅程脚本专用，前端不用。演示账号由另一个子会话正在创建，主会话会把 customer_id 发给你；收到之前先做第 1 项，场景 4、5 和只读部分可以先用种子客户 A、B 走。初始密码 `Test@1234`。
   - 每个场景记下实际步骤、用的账号、结果；截图存到 `output/截图/D9/`（该目录不提交）。走不通的步骤写清是前端问题还是后端问题，后端问题只报告不改。
3. **修前端缺陷**：演示中发现的前端问题直接修，保持最小改动，Element Plus 有组件的用组件；不用 `v-html`，模型输出按纯文本渲染，金额按字符串原样显示。
4. **构建**：`npm run build` 生成 `frontweb/dist/`（已 gitignore，不提交），报告里写构建结果和产物大小。

## 只改这些文件
只改 `frontweb/`。不改 `backend/`、`output/`（截图目录除外）、`docs/`（交接报告除外）。另两个后端子会话同时在 `backend/scripts/` 和 `output/05-验收/` 上工作。

## 测试（适度测试）
- `npm test` 全部通过；`npm run build` 通过。
- 浏览器只复测受影响的页面和 5 个演示场景，不做全站回归。

## 环境与禁止
- 在你的 worktree 里工作，开工先 `git merge --ff-only main`，在 worktree 里 `npm install`（或复用主检出的 `node_modules`，报告里写明）。
- 后端用已在运行的 8010，**不要启动、停止或重启 uvicorn**。5173 跑的是主检出的代码，验证你的改动需要在 worktree 里另起一个 Vite（例如 `npx vite --host 127.0.0.1 --port 5181 --strictPort`，代理仍指向 8010），用完立即结束，报告里写明端口和"已结束"；后台 Vite 关闭后子进程可能残留，按 PID 核实。
- 浏览器操作一律用 ego-browser 技能，不用 chrome-devtools 或 Claude Browser。往登录框填值前先清空（浏览器会自动填 `academic01`），或直接点快捷登录。窗口窄于 768 会触发窄屏降级，需要时把视口设到 1440 宽。
- 数据：只在两个旅程账号上做写操作；不碰种子客户（含客户 A、B、9 个边界客户、5 位样例客户）和测试甲（77445）的数据；不上传、不删除知识库文档；不跑种子或导入脚本；不改 Docker。
- 不提交 `.env`、`.env.local`、`.claude/settings.local.json`。

## 提交与报告
在你的分支上提交，Conventional Commits 中文信息，结尾一行 `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`。不推送、不合并、不建 PR。交接报告存为 `docs/交接/D9前端去Mock与演示交接报告.md`（简短，中文）：分支与提交号；删除和修改的文件清单；`grep` 复查结果；`npm test` 与构建结果；5 个场景每步的结果、用的账号、截图文件；发现的前端缺陷与修复；后端问题（只报告）；手写而非 Element 组件的地方及理由；自行定下的细节（单列一节）；启动过的端口和"已结束"。
