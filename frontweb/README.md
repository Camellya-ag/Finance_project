# 智能财富管家 · Vue 3 前端

所有页面只调用 `src/api/index.js`，直连真实后端；Mock 代码已在 D9 全部删除（OQ-36），构建产物只产出真实模式。

## 启动方式

### 开发（对接本地后端）

```bash
npm install
npm run dev
```

启动后端（默认 `http://127.0.0.1:8010`）后访问 `http://127.0.0.1:5173/`。开发期 Vite 把 `/api` 代理到后端，前后端同源，不需要配置 CORS。代理目标可用 `VITE_BACKEND_TARGET` 覆盖：

```dotenv
VITE_BACKEND_TARGET=http://127.0.0.1:8010
```

> Git Bash 下如果用命令行传 `VITE_API_BASE_URL=/api`，需要加 `MSYS_NO_PATHCONV=1`，否则 `/api` 会被转换成 Windows 路径。

身份只取自后端登录响应：兼容 `access_token`/`token`、`employee_role`/`role`，不要求后端 Token 必须能被前端解析。Token 与最小会话信息存在 `sessionStorage`；401 统一清除，403 只提示。切换角色必须退出后重新登录，没有免密切换。

### 生产构建（后端挂载 dist）

```bash
npm run build
```

把生成的 `dist/` 交给后端作为静态目录挂载，页面与接口同端口。构建产物使用相对资源路径，不需要额外配置。

## 测试账号

真实后端种子账号（`backend/scripts/seed_data.py`），统一初始密码：`Test@1234`。登录页有按角色分组的快捷登录。

| 账号 | 角色 |
| --- | --- |
| `wangjianguo` / `chenxiulan` | 客户（只能查看本人数据；2026-12-08 起 customer_a/b 已删除，OQ-50） |
| `advisor_li` / `advisor_zhou` | 理财顾问 |
| `manager_sun` / `manager_wu` | 客户经理 |
| `risk_qian` | 风控专员 |
| `analyst_zhao` | 内部员工（经营分析） |
| `admin` | 管理员 |

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VITE_API_BASE_URL` | `/api` | 接口前缀 |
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

```bash
npm test
npm run build
```

`tests/api.test.mjs` 覆盖请求封装的端到端行为：业务码透传与金额字符串原样、Token 续约、401 清会话、403 保留会话、multipart 上传、SSE 的 UTF-8 跨包/CRLF/半帧/缺少 [DONE] 中断判定，以及风评、画像、图谱、数据分析各接口的路径与方法。不依赖 Mock，全部针对真实请求封装。
