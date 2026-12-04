# 智能财富管家 · Vue 3 前端

高保真原型，同时可直接作为正式前端继续演进。所有页面只调用 `src/api/index.js`，通过 `VITE_USE_MOCK` 切换本地 Mock 与真实后端，**两种模式下页面代码完全相同**。

## 启动方式

### 方式一：Mock 模式（默认，无需后端）

```bash
npm install
npm run dev
```

访问 `http://127.0.0.1:5173/`。未设置 `VITE_USE_MOCK` 时按 `true` 处理，所有请求由 `src/api/mock/` 应答，返回结构与真实接口一致：`{ code, message, data, trace_id }`。

### 方式二：对接真实后端

在项目根目录创建 `.env.local`：

```dotenv
VITE_USE_MOCK=false
VITE_API_BASE_URL=/api
VITE_DEMO_SWITCH=false
```

启动后端（默认 `http://127.0.0.1:8010`），然后：

```bash
npm run dev
```

开发期 Vite 把 `/api` 代理到后端，前后端同源，不需要配置 CORS。代理目标可用 `VITE_BACKEND_TARGET` 覆盖：

```dotenv
VITE_BACKEND_TARGET=http://127.0.0.1:8010
```

> Git Bash 下如果用命令行传 `VITE_API_BASE_URL=/api`，需要加 `MSYS_NO_PATHCONV=1`，否则 `/api` 会被转换成 Windows 路径。

身份只取自后端登录响应：兼容 `access_token`/`token`、`employee_role`/`role`，不要求后端 Token 必须能被前端解析。Token 与最小会话信息存在 `sessionStorage`；401 统一清除，403 只提示。

### 方式三：生产构建（后端挂载 dist）

```bash
npm run build
```

把生成的 `dist/` 交给后端作为静态目录挂载，页面与接口同端口。构建产物使用相对资源路径，不需要额外配置。

## 演示账号

统一初始密码：`Test@1234`

| 账号 | 角色 | 说明 |
| --- | --- | --- |
| `wangjg` / `chenxl` | 客户 | 只能查看本人数据，金额不掩码 |
| `linxiao` / `guming` | 理财顾问 | 名下客户、推荐、申购赎回、风评 |
| `zhoumin` / `wuqian` | 客户经理 | 名下客户、转账、信息更新、工单 |
| `xutao` | 风控专员 | 预警处置、图谱、投顾只读 |
| `chenmo` | 经营分析 | NL2SQL、图谱 |
| `admin` | 管理员 | 知识库、全部客户 |

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VITE_USE_MOCK` | `true` | `true` 走本地 Mock；`false` 走真实后端 |
| `VITE_API_BASE_URL` | `/api` | 接口前缀 |
| `VITE_DEMO_SWITCH` | `false` | 仅 Mock 模式下允许免密切换身份；真实后端模式强制关闭 |
| `VITE_DEMO_TODAY` | 系统日期 | 覆盖“今天”，用于演示风评过期等时间边界 |
| `VITE_BACKEND_TARGET` | `http://127.0.0.1:8010` | 开发期 `/api` 代理目标 |

## 前端约定

- Token 与最小会话信息存 `sessionStorage`，关闭标签页即失效；响应头带 `X-Renewed-Token` 时自动替换本地 Token。没有退出接口，退出只清前端会话。
- 业务成败看响应体 `code`，不看 HTTP 状态；业务码 `1001`–`1005` 的 HTTP 状态是 200。`401` 才清 Token 并回登录页，`403` 只提示不跳转。
- 流式输出用 `POST /api/chat/stream` + `fetch` 读 `ReadableStream`，按空行切分 SSE 事件（`meta` / `delta` / `final` / `error` / `done`），消息和 Token 不进 URL。
- 知识库上传用 `multipart/form-data`，不设 `Content-Type`，让浏览器生成边界。
- 金额在响应里是字符串；前端用整数分做比较，不转浮点；阈值判断一律“严格大于”。
- 只展示服务端返回的掩码值，前端不对真实数据二次脱敏；因此拿不到明文，无法被直接调接口绕过。
- Agent 回复、知识片段、SQL 结果全部用 `{{ }}` 插值按纯文本渲染，不使用 `v-html`。
- 申购、赎回、转账每次请求生成新的 `Idempotency-Key`；同一笔请求重复提交（确认连点、网络重试）才复用同一个键。

## 接口对接说明

路径已按 `API接口设计.md` 第十节对照表调整。以下接口因后端文档未给出完整请求/响应字段，前端按推断实现，需要后端确认：

| 接口 | 推断内容 |
| --- | --- |
| `POST /api/operation/confirm` | 请求 `{confirm_token, operator}`，响应 `data.transaction_no` |
| `PUT /api/operation/contact` | 请求 `{customer_id, phone}` |
| `GET /api/profile`（列表）/ `GET /api/customer/list` | 文档只定义 `GET /api/profile/{customer_id}`，列表端按 `GET /api/profile` + 分页推断；客户归属筛选另用 `/api/customer/list` |
| `POST /api/analyst/sql` | 文档未单列 SQL 直查接口，主流程走 `POST /api/chat`（`agent_type=analyst`） |
| `POST /api/knowledge/upload` | 请求体字段按 `{title, collection, file}` 推断（multipart） |
| `GET /api/notifications` | 响应 `data.items` 为通知数组 |

## 验证

Mock 模式下的可重复验证：

```bash
npm run build
node .verify-a.mjs
```

`.verify-a.mjs` 覆盖提示词 A 的 45 个用例（预警分级 9、风评边界 4、金额阈值 6、中文数字解析、客户映射、预警数据自洽）。页面上另有可点击的验收按钮：风控分级用例、风评一键验收、业务操作阈值边界与客户映射、意图测试集、SQL 安全用例。

真实后端模式可用项目外的极简假后端做端到端验证：

```bash
PORT=8010 node D:/document/jingrong/output/fake-backend/server.mjs
MSYS_NO_PATHCONV=1 VITE_USE_MOCK=false VITE_API_BASE_URL=/api \
  VITE_BACKEND_TARGET=http://127.0.0.1:8010 npm run dev -- --port 5175
```

验证项包括：登录（不透明 Token）、客户目录、各角色页面渲染、知识库上传、预警处置、工单流转、SSE 两段流式输出与 XSS 纯文本渲染。
