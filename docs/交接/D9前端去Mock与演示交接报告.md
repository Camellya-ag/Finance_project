# D9 前端去 Mock 与演示交接报告

日期：2026-12-06 · 子会话：D9 前端去 Mock 与演示 · 分支：`claude/d9-frontend-nomock-129d87`

## 1. 分支与提交

| 提交 | 内容 |
| --- | --- |
| `79c9ef9` | feat(frontweb): 删除全部 Mock 代码，仅保留真实后端模式（OQ-36） |
| `aad3869` | fix(frontweb): 页面标题与描述去掉「高保真原型」时代字样 |
| （本报告） | docs: D9 前端去 Mock 与演示交接报告 |

未推送、未合并。只改了 `frontweb/`（本报告除外）。

## 2. 删除的文件（git rm，净删 5,922 行）

- `src/api/mock/`（chat.js、index.js）
- `src/api/fixtures.js`、`src/data/mock.js`
- `src/utils/` 下 7 个只被 Mock 消费的模块（amount/common/masking/risk/sql/suitability/workorder，逐一 grep 引用后确认）
- `src/views/` 下 10 个 Mock 版视图（AdvisorView、AnalystView、AssessmentView、DashboardView、GraphView、KnowledgeView、OperatorView、ProfileView、RiskView、WorkOrderView）+ 无人引用的 UnavailableView
- Mock JWT 签发/解析/本地认证、`VITE_USE_MOCK` 开关、免密切换角色（随各文件重写一并删除）

## 3. 修改的文件

| 文件 | 改动 |
| --- | --- |
| `src/api/index.js` | 删 mockRequest/mockChatStream 与 USE_MOCK 全部分支，保留真实 fetch/SSE |
| `src/data/auth.js` | 重写：只留 DEFAULT_PASSWORD、LIVE_ACCOUNTS（9 个真实账号）、ROUTE_ROLES |
| `src/router/index.js` | 删三选一逻辑，固定加载 Live*View |
| `src/store.js` | 重写精简：会话 + 通知 + can()，删 switchRole/saveAssessment/publishEvent 等 Mock 逻辑 |
| `src/App.vue` | 删 USE_MOCK、风控徽标条件、免密切换角色区块、Mock 通知按钮；环境标签固定「已连接后端」 |
| `src/components/ChatWorkspace.vue` | 删 USE_MOCK 7 处分支与 display_blocks 处理；历史键固定 `jr_chat_live_`；恢复历史按钮固定显示 |
| `src/views/CustomerServiceView.vue` | 删 USE_MOCK 及 live 模式本就不执行的 onMounted 知识库加载、知识库状态卡、人工转接按钮；意图路由验收保留 |
| `src/views/ProductsView.vue` | 删 USE_MOCK、normalize 与参数转换；types 固定真实值 |
| `src/views/LoginView.vue` | 账号表固定 LIVE_ACCOUNTS，文案分支固定真实模式 |
| `src/styles/main.css` | 删死样式（.role-switch、.page-heading 系列） |
| `vite.config.js`、`.env.example`、`index.html`、`tests/api.test.mjs` | 删 Mock 注释/环境变量/分支；index.html 标题改「智能财富管家」 |
| `README.md` | 重写：真实模式启动说明、9 账号表、删 Mock 三方式 |

**grep 复查**：`grep -ri "mock" frontweb/src` 无任何输出；残留仅 README 中「Mock 代码已在 D9 全部删除」的说明性文字。

## 4. 测试与构建

- `npm test`：15/15 通过
- `npm run build`：✓ built in 32.99s，dist 1.8MB；有一条 >500kB chunk 警告（ChatWorkspace 内含 echarts），仅警告不影响产物

## 5. 五个演示场景结果（截图在 `output/截图/D9/`，浏览器 ego-browser，视口 1440）

### 场景 1：客户A完整旅程 ✅

写操作全部使用旅程账号 `zz_d9_journey_a`（customer_id 239467，C4 风评预置有效）。种子客户与测试甲 77445 零写操作。

| 步骤 | 结果 | 截图 |
| --- | --- | --- |
| 客服咨询产品 | RAG 回答附 5 条来源引用 | 11a |
| 产品目录/适当性：R5（F000045） | 不通过：1005 LEVEL_EXCEEDED，C4 最高可购 R4 | 11b/11c |
| R4（F000004）适当性 | 通过 | 11d |
| advisor_li 申购 R5 | 被拦截（code 1005） | 11e |
| advisor_li 申购 R4 2万 | 返回待二次确认卡片（>1万触发） | 11f |
| 确认申购 | 受理成功：流水 T202612062337291f60265b、工单 WO202612062337293af048 | 11g |
| 旅程甲客服查交易进度 | 见该笔流水 | 11j |
| 旅程甲查持仓 | 合并份额 76365.9712 | 11i |

### 场景 2：客户B风控触发 ✅

写操作全部使用旅程账号 `zz_d9_journey_b`（customer_id 239468，C1）。

| 步骤 | 结果 | 截图 |
| --- | --- | --- |
| R2（F000002）申购 | 被拦截（C1 最高 R1） | 12a |
| R1（F000001）30万 → 确认 | 受理 T20261206234248e2ef3ae9 | 12b/12c |
| 风控预警 | 即时生成 ALT20261206234248018530（命中 RW-006 大额 + RW-017），黄色级别 | 12d |
| risk_qian 处置 | 开始处理 → 填结论确认 → 状态「已确认」 | 12e |
| 工单流转 | WO20261206234248bcf0a7 自动转「待审核」 | 12f |
| admin 审核 | 审核通过 → 「已完成」，flow_log 4 条流转留痕 | 12g |

### 场景 3：多Agent联动 ⚠️ 部分成功（一处后端缺陷）

| 步骤 | 结果 | 截图 |
| --- | --- | --- |
| 客服可疑提问 ×3（同会话） | 第 3 次触发 ALT20261206234844081fc0（低 · 疑似洗钱 · 可疑意图） | 13a |
| 风控通知面板 | 「可疑意图待核查」+ 场景2预警 + 工单状态变化 全部收到 | 13b |
| 投顾通知面板 | 预警广播同样收到 | 13d |
| 投顾页推荐风控提示 | ❌ 未展示，后端 `risk_alert_notice` 返回 null（见第 7 节） | 13c |

### 场景 4：NL2SQL ✅

- advisor_zhou「各风险等级分别有多少客户」→ 生成 SQL 带行范围改写（customer_id IN …），表格 + 柱状/饼图切换正常（04a）
- analyst_zhao 汇总查询 → SQL 带 `HAVING COUNT(DISTINCT customer_id)>=3` 聚合保护；问「客户王建国的持仓明细」→ 被拒话术「内部员工只能查询汇总统计…」（04b）

### 场景 5：GraphRAG ✅

- 投顾页「客户A持有的产品属于哪些行业」→ 行业穿透回答 + 持仓明细表（05a）
- 图谱页统计 119 节点/458 关系；客户 1194 四层子图 8 节点 8 关系（05b）

## 6. 前端缺陷与修复

1. **浏览器标签页标题仍为「高保真原型」字样** → 已修（commit aad3869）：title 改「智能财富管家」、meta description 改「智能财富管家系统」，复测生效。
2. 员工视角画像页冒烟（smoke-员工画像页.png）正常；脱敏（王**/旅**/137****5678）全站正常。

除上述外未发现前端缺陷。无手写替代 Element 组件的情况——演示涉及的表格、弹窗、表单、菜单、分页、通知全部使用 Element Plus 现有组件。

## 7. 后端问题（只报告，未修）

1. **投顾推荐 SSE final 的 `risk_alert_notice` 为 null**：客户 239468 当时有 2 条未处理预警（ALT…018530 未处理 + ALT…081fc0），按 FR-803 应返回非空提示；但推荐内容本身正确（C1 只推 R1 产品）。`backend/app/service/recommendation.py` 中 OPEN_ALERT_STATUSES=("未处理","处理中") 的判断逻辑表面看似正确，疑似查询条件、状态字符串或时序问题，建议后端排查。
2. **申购确认后立即查持仓返回旧值**（199,700），数秒后复查正确（219,670）：疑似缓存失效滞后或读写竞态，建议后端排查一致性策略。

## 8. 自行定下的实现细节

- 登录页快捷登录以 `LIVE_ACCOUNTS`（9 个真实种子账号）为准，按角色分组（客户/理财顾问/客户经理/风控/内部员工/管理员）。
- 环境标识固定文案「已连接后端」（原 Mock/真实双态简化为单态）。
- 客服页 live 模式本就不执行的 onMounted 知识库加载整段删除（保持原行为，不是新增删减）。
- `chatStream` 的 final 事件只保留真实后端的 blocks 结构路径，删去 Mock 的 display_blocks 兼容层。

## 9. 端口与进程

- 后端 8010：任务要求不动，未启动/停止/重启，演示全程共用。
- Vite 5181（worktree 验证用，后台任务 bn2hh8uwx）：**已结束**——先 TaskStop 停主进程，核实 5181 仍 LISTENING（PID 31164），`taskkill /T /F` 结束进程树（含子进程 25680），复查 `netstat` 无 5181 监听，端口确认释放。
- 5173（主检出）：本会话未启动也未占用。
