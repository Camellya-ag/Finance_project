# XX科技·智能财富管家系统 API 接口设计

> 2026-12-09 阻断项变更（OQ-58）：新增 `GET /api/risk/rules`，使用 `alert.view` 权限，返回规则版本、items 和 total；items 含 rule_id、name、condition、parameters、risk_level、enabled。业务操作 Agent 新增持仓、交易和客户资料三个只读意图；分别使用 profile.view、transaction.view、profile.view，并在执行时复核客户对象权限。投顾推荐响应每项增加 vector_score、graph_score、fusion_score。客服转人工响应包含请求 id 和状态，不代表已经接通；其新表迁移须经开发者批准后执行。

- **设计日期** 2026年12月4日
- **文档状态** 讨论稿。交付清单第 4 项"API 接口文档"由两部分组成：Swagger（代码生成）加本文（约定、权限、状态流转、错误处理、事件载荷）。代码落地后，Swagger 的模型以本文为准；两者不一致时改代码或改本文，不能各说各的。
- **依据** [需求文档 v4.53](../../input/需求文档.html) §1.5（认证与脱敏）、§4（各阶段接口）、§6（接口契约）；[总体架构设计](总体架构设计.md)；[表设计](表设计.md)；[决策记录](../02-需求分析/决策记录.md)（尤其 OQ-06、OQ-07、OQ-08、OQ-09、OQ-16、OQ-29）。
- **路径口径**（OQ-07）：以需求 §6.6 的清单为准。§4 各阶段正文里出现、§6.6 没列的接口一并补齐；正文与 §6.6 路径不同的，§6.6 为主路径，正文路径保留为别名。第九节列出全部差异。

---

## 一、通用约定

### 1.1 请求

| 项 | 约定 |
| --- | --- |
| 前缀 | 所有业务接口在 `/api` 下 |
| 格式 | `Content-Type: application/json; charset=utf-8`。知识上传用 `multipart/form-data` |
| 认证 | 除 `/api/health`、`/api/auth/login`、`/docs`、`/api/docs` 外，都要带 `Authorization: Bearer <token>` |
| 身份 | 只认 Token 里的用户（NFR-11）。请求体里的 `user_id` 可以不传；传了且与 Token 不一致，返回 403 |
| 金额与份额 | 请求里可以传数字或字符串；响应里一律是字符串，如 `"10000.01"`、`"1234.5678"`，避免浮点精度丢失 |
| 时间 | ISO 8601，带时区，如 `2026-12-04T14:30:00+08:00`。日期用 `2026-12-04` |
| 分页 | 查询参数 `page`（从 1 开始，默认 1）、`page_size`（默认 20，最大 100）。响应 `data` 为 `{items, total, page, page_size}` |
| 幂等 | 申购、赎回、转账必须带请求头 `Idempotency-Key`（客户端生成的 UUID），缺少时返回 400；风评提交用请求体里的 `request_id` 起同样作用。同一个键重复提交，返回第一次的结果。其他写操作（画像更新、工单流转、预警处置、知识上传）不要求幂等键，重复提交由状态机或内容比对挡住 |
| 长度限制 | 对话 `message` 最长 2000 字；上传文件最大 10 MB |

### 1.2 统一响应

所有接口（SSE 除外）都返回需求 §6.1 的结构：

```json
{
  "code": 200,
  "message": "success",
  "data": {},
  "trace_id": "8f14e45f-..."
}
```

`trace_id` 也会放在响应头 `X-Trace-Id` 里，与日志、事件信封里的一致（NFR-05）。`trace_id` 只由服务端生成，请求里带的 `X-Request-ID` 一律忽略，避免伪造的编号混进日志和审计。

### 1.3 状态码

HTTP 状态码只表示协议层的结果；业务结果看 `code`。

| code | HTTP | 含义 | 本系统何时返回 |
| --- | --- | --- | --- |
| 200 | 200 | 成功 | 包括"需要二次确认"和"需要补充参数"这类正常的中间状态，用 `data.status` 区分 |
| 400 | 400 | 参数错误 | 缺字段、格式错、问卷未答完、非法的状态流转（工单、预警）、确认令牌已失效 |
| 401 | 401 | 未认证 | 无 Token、Token 过期、签名不对、登录失败 |
| 403 | 403 | 无权限 | 角色不允许、不是自己负责的客户、会话不属于自己、换人确认、NL2SQL 安全校验拒绝（`message` 固定为"不允许执行该操作"，FR-302） |
| 404 | 404 | 资源不存在 | 客户、产品、预警、工单、文档、会话不存在 |
| 500 | 500 | 服务内部错误 | 未预期的异常、配置缺失（如适当性矩阵未加载） |
| 1001 | 200 | LLM 调用失败 | 主模型重试 3 次、备用模型也失败。`data.reply` 是兜底话术 |
| 1002 | 200 | 知识库检索无结果 | 最高分低于集合阈值。`data.reply` 或 `data.results` 给出兜底 |
| 1003 | 200 | SQL 生成失败 | LLM 没能生成可解析的 SELECT |
| 1004 | 200 | 风控规则触发 | **本期不返回**。本期不拦截交易（架构 4.5），预警只供事后核查。保留此码，将来做实时拦截时使用 |
| 1005 | 200 | 适当性不匹配 | 适当性检查不通过，包括风评过期、需人工审核。`data.reason_code` 说明原因 |
| 429 | 429 | 请求过多 | 登录限流触发（第七节）。HTTP 状态和 `code` 都是 429 |

**错误响应**的 `data` 可以是 `null`，也可以带细节，例如参数错误时：

```json
{"code": 400, "message": "参数错误", "data": {"errors": [{"field": "amount", "msg": "必须大于 0"}]}, "trace_id": "..."}
```

不返回异常堆栈、SQL 原文、框架默认错误页（FR-003）。

**1005 的原因码**

| reason_code | 含义 |
| --- | --- |
| `LEVEL_EXCEEDED` | 产品等级高于客户允许的最高等级 |
| `ASSESSMENT_EXPIRED` | 风评过期，需重测（FR-209） |
| `ASSESSMENT_MISSING` | 没有风评（空画像，FR-808） |
| `MANUAL_REVIEW` | 年龄熔断，需人工审核（FR-205） |
| `INCOME_ASSET_LIMIT` | 无收入且资产不足 1 万，只能买 R1–R2 |
| `PRODUCT_NOT_ON_SALE` | 产品不是"在售" |

### 1.4 认证与 Token

- **登录**：`POST /api/auth/login`，见 2.1。
- **Token**：HS256，有效期 24 小时，载荷为 `{user_id, username, user_type, employee_role 或 customer_level, exp}`（需求 §1.5），密钥在 `.env`。
- **自动续期**：需求要求"每次访问自动续期"。JWT 本身不能延长，所以剩余有效期少于 12 小时的请求，在响应头 `X-Renewed-Token` 里返回一个新 Token，客户端替换即可。
- **登录失败**：用户名不存在和密码错误返回同一句提示，不暴露账号是否存在。账号状态不是"正常"时同样返回 401。
- **退出**：没有退出接口。Token 是无状态的，前端删除 `sessionStorage` 里的 Token 即退出（Token 在到期前理论上仍有效，演示系统可以接受）。

### 1.5 响应中的敏感字段

| 场景 | 处理 | 依据 |
| --- | --- | --- |
| 客户查看本人数据 | 金额不掩码；证件号、手机号、银行卡仍按规则掩码 | OQ-16 |
| 登录者看本人姓名 | 登录响应的 `user.real_name` 给全名，界面顶栏和欢迎语显示全名；其他人的姓名照旧按规则处理 | OQ-44 |
| 员工通过 REST 接口查看客户 | 证件号、手机号、银行卡掩码，姓名显示全名 | OQ-16 |
| 对话回复、SSE 输出 | 证件号、手机号、银行卡掩码，姓名只留姓 | FR-006 |
| 同名消歧时 | 候选客户显示"姓 + 手机尾号"，如 `王** 尾号 1234` | FR-507 |

掩码规则：证件号、手机号保留前 3 后 4，姓名只留姓，银行卡只留后 4（需求 §1.5.1）。掩码在服务端完成，前端拿不到明文。

---

## 二、接口清单

**角色缩写**：客 = 客户，顾 = 理财顾问，经 = 客户经理，风 = 风控专员，管 = 管理员。"本人"指客户只能访问自己；"名下"指员工只能访问自己负责的客户（`advisor_id` 或 `manager_id` 是自己，NFR-12）；风控专员和管理员可访问全部客户。

### 2.1 系统与认证

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| GET | `/api/health` | 公开 | 健康检查 | FR-001 |
| GET | `/docs`、`/api/docs` | 公开 | Swagger | FR-001 |
| POST | `/api/auth/login` | 公开 | 登录 | FR-005 |

**`GET /api/health`** 进程能处理请求就返回 200，`data` 里给各组件状态，供启动自检和演示使用：

```json
{"status": "ok", "components": {"mysql": "up", "redis": "up", "milvus": "up", "neo4j": "up", "minio": "up"}}
```

某个组件不通时，对应值为 `down`，`status` 为 `degraded`，HTTP 仍为 200。LLM 和 Embedding 不在这里检查，由启动自检脚本单独调用（架构第五节），避免每次健康检查都产生外部调用费用。 `data.reasons` 给出每个 `down` 组件的简短原因，例如连接被拒绝、认证失败，不含密码和内部地址。

**`POST /api/auth/login`**

```json
// 请求
{"username": "advisor_li", "password": "Test@1234"}
// data
{"access_token": "eyJ...", "token_type": "Bearer", "expires_in": 86400,
 "user": {"id": 1, "username": "advisor_li", "user_type": "EMPLOYEE", "role": "理财顾问", "display_name": "李**",
          "real_name": "李明"}}
```

- `real_name` 是登录者本人的全名（2026-12-07 加，OQ-44），只用于本人界面的顶栏和欢迎语；`display_name` 仍是掩码后的姓名，服务端日志、审计和其他地方继续用掩码值。

### 2.2 对话

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| POST | `/api/chat` | 全部 | 统一入口，按 `agent_type` 路由 | FR-801 |
| POST | `/api/chat/customer` | 全部 | 客服，等于 `agent_type=customer` | FR-104 |
| POST | `/api/chat/advisor` | 顾、风、管 | 投顾 | FR-407 |
| POST | `/api/chat/analyst` | 顾、经、风、管 | 数据分析 | FR-306 |
| POST | `/api/chat/operator` | 顾、经、风 | 业务操作 | FR-501 |
| POST | `/api/chat/stream` | 同上 | 流式对话，直接返回 SSE | FR-805 |
| GET | `/api/chat/stream?stream_id=` | 同上 | 流式对话的拉流端（两步调用的第二步） | FR-805 |
| GET | `/api/chat/session/{session_id}/history` | 会话所有者 | 会话历史 | FR-702 |

请求带了 `customer_id` 时，入口在进入 Agent 之前先核对：客户不存在返回 404，不在本人或名下范围返回 403，都不写会话归档（流式接口同样是普通 HTTP 错误，不进事件流）。2026-12-05 曾因先归档后授权，带不存在的客户 ID 留下孤儿归档，已改。

`agent_type=risk` 只能走统一入口，角色为风、管。各 Agent 的意图是否允许，在授权里再判一次（例如顾问在客服 Agent 里说"帮客户申购"，会因客服 Agent 只读而被拒，架构 4.2）。

**请求**（需求 §6.2，增加了 `confirm_token`、`stream`）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `agent_type` | string | 统一入口必填 | `customer`、`advisor`、`risk`、`analyst`、`operator` |
| `session_id` | string | 是 | 客户端生成的 UUID。第一次出现时，会话归属于当前用户；之后若归属不是当前用户，返回 403 |
| `message` | string | 是 | 1–2000 字 |
| `customer_id` | int | 否 | 员工代客户咨询时指定客户，要过对象级授权。客户角色不用传，传了也只能是本人 |
| `confirm_token` | string | 否 | 点"确认"按钮时带上，见第五节 |
| `stream` | bool | 否 | 为 true 时不直接回答，返回 `stream_id`，用于两步流式调用 |
| `context` | object | 否 | 额外上下文，如前端当前页面 |
| `user_id` | string | 否 | 兼容需求 §6.2，只做一致性校验 |

**响应 `data`**：需求 §6.2 的公共字段加各 Agent 的专有字段。

| 字段 | 说明 |
| --- | --- |
| `session_id`、`turn_no`、`agent_type` | 会话、轮次 |
| `reply` | 回复正文（已脱敏） |
| `intent`、`confidence` | 意图与置信度。置信度低于 0.6 时 `intent` 为 `clarify`，`reply` 是追问（FR-104） |
| `source_references` | `[{source, title, source_id, score, doc_key, version, access_scope}]`，知识来源；后三个字段来自 `fin_knowledge_meta`，向量检索与关键词降级都返回 |
| `tool_calls` | `[{tool, status, execution_time_ms}]`，不含入参与结果，避免泄露和响应过大 |
| `suggestions` | 推荐的后续问题 |
| `degraded` | 本轮是否用了降级（`milvus`、`embedding`、`llm_backup`），没有为空数组 |

| Agent | 专有字段 | 需求 |
| --- | --- | --- |
| 客服 | `sources`（与 `source_references` 内容相同，兼容 §4 Phase 1 的字段名）、`fallback`（是否兜底话术）；持仓查询加 `holdings` `[{product_id, product_code, product_name, product_type, risk_level, shares, cost_amount, current_value, profit_loss}]`，交易进度加 `transactions` `[{transaction_no, transaction_type, product_name, amount, shares, status, trade_time, confirm_date}]`，这两种意图的 `reply` 只给一句汇总，明细由前端渲染成表格和图表（2026-12-05 定） | FR-105、FR-109 |
| 投顾 | `recommendations`（同 2.6 推荐接口的列表）、`reasoning`、`risk_alert_notice` | FR-405、FR-803 |
| 数据分析 | `sql`、`query_result` `{columns, rows, total_rows, truncated}`。`rows` 里整数（计数）是数字，带小数的值（金额、份额、占比）是字符串并保留末尾的 0，如 `"12.50"`（2026-12-05 定，与第十节金额口径一致） | FR-304 |
| 业务操作 | `action`（匹配的业务接口名）、`params`（已抽取的参数，已脱敏）、`status`、`pending_confirm`、`result` | FR-501 至 FR-504 |
| 风控 | `alerts`（查询结果）或 `handled`（处置结果） | FR-605 |

业务操作的 `status` 取值：

| status | 含义 | 下一步 |
| --- | --- | --- |
| `need_more_info` | 缺参数，`reply` 是追问，如"请问申购金额是多少" | 用户补充 |
| `need_disambiguation` | 同名客户或产品名模糊，`candidates` 列出候选 | 用户选择 |
| `pending_confirm` | 需要二次确认，`pending_confirm` 为 `{confirm_token, summary, expires_at}` | 用户确认 |
| `accepted` | 已受理，`result` 含流水号、工单号 | — |
| `rejected` | 被拒，`reply` 说明原因，`code` 为 403 或 1005 | — |

**会话历史** `GET /api/chat/session/{session_id}/history?page=&page_size=` 返回 `[{turn_no, role, agent_type, content, intent, create_time, trace_id, payload}]`，内容为归档时的脱敏版本；`trace_id` 与 `payload`（结构化渲染数据，OQ-45，见 2.14）只在助手消息上有值。会话不属于当前用户返回 403；会话不存在返回 404。

### 2.3 流式输出（SSE）

需求 §6.6 写的是 `GET /api/chat/stream`。GET 只能把消息放在 URL 里，会进访问日志，所以提供两种调用方式（架构 4.10）：

| 方式 | 调用 | 适用 |
| --- | --- | --- |
| 直接流 | `POST /api/chat/stream`，请求体同 `/api/chat`，响应直接是事件流 | **Vue 前端使用这一种**：`fetch` 发 POST 并带 `Authorization` 头，读 `response.body` 的 `ReadableStream`，按空行切分事件（架构 3.4） |
| 两步流 | `POST /api/chat` 带 `stream: true`，返回 `{stream_id}`；再 `GET /api/chat/stream?stream_id=...` 拉流 | 保留给浏览器原生 `EventSource`（它只能发 GET、不能加请求头），也满足需求 §6.6 的 GET 路径。前端不用 |

`stream_id` 是随机 UUID，60 秒内有效，只能用一次，绑定发起人。GET 端如果带了 Token，必须与发起人一致；不带 Token 时，凭 `stream_id` 本身访问。

**事件格式**（`Content-Type: text/event-stream; charset=utf-8`）

```
event: meta
data: {"session_id": "...", "turn_no": 3, "intent": "产品咨询", "confidence": 0.92}

event: delta
data: {"text": "XX稳健增利债券A的起投金额是"}

event: delta
data: {"text": "1000元，申购后T+1确认。"}

event: final
data: {"source_references": [...], "pending_confirm": null, "degraded": []}

data: [DONE]
```

- `delta` 是按句缓冲并脱敏后的片段（架构 4.10），一次回答至少 2 个 `delta`（FR-805）。
- 出错时发 `event: error`，`data` 为 `{code, message}`，然后照样发 `[DONE]`。
- 最后一个事件固定为 `data: [DONE]`。性能测量时，Agent 完整回答的耗时计到收到它为止（OQ-31）。

### 2.4 知识库

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| POST | `/api/knowledge/upload` | 管 | 上传文档或新版本 | FR-103、FR-108 |
| GET | `/api/knowledge/list` | 管 | 文档列表 | FR-103 |
| DELETE | `/api/knowledge/{id}` | 管 | 删除（改为过期） | FR-103 |
| POST | `/api/knowledge/search` | 全部 | 知识检索 | FR-102 |

**上传** `multipart/form-data`

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `file` | 是 | txt、md、docx，最大 10 MB。按文件内容判断类型，不只看扩展名 |
| `knowledge_type` | 是 | 产品说明、政策法规、FAQ、操作指南、市场研报 |
| `doc_key` | 否 | 传已有文档的 `doc_key` 表示上传新版本；不传表示新文档 |
| `title` | 否 | 默认取文件名 |
| `access_scope` | 否 | 公开（默认）或内部 |
| `expire_at` | 否 | 默认：政策 1 年，产品半年（DR-06） |

响应 `data`：`{id, doc_key, version, status, chunk_count, milvus_collection}`。同步处理：解析、切块、向量入库都完成才返回。内容与已有有效版本的 `content_hash` 相同时，返回 400"内容未变化"。MinIO 对象名由服务端生成，不使用用户提供的文件名，防止路径穿越。

**删除**：状态改为过期，删除该文档的向量，MinIO 原文移到 `archive/`，发布 `knowledge_update`。返回 `{id, status: "过期", deleted_vectors}`。

**检索**

```json
// 请求
{"query": "基金申购后多久确认", "collection": "faq", "top_k": 3}
// data
{"results": [{"content": "问：基金申购后多久确认？\n答：……T+1……15:00……", "score": 0.91,
              "source": "高频问答对.txt", "source_id": 1, "title": "基金申购后多久确认?", "chunk_index": 12,
              "doc_key": "faq-t1", "version": "v1", "access_scope": "公开"}],
 "degraded": []}
```

- `collection` 取 `faq`、`product`、`policy`，不传则三个都查、合并排序。
- `top_k`、`min_score` 不传时用集合默认值（需求 §3.4）。
- 客户角色只召回 `access_scope=公开` 的切片（FR-108）。
- 没有结果高于阈值时 `code=1002`，`results` 为空数组。

### 2.5 客户画像与风评

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| POST | `/api/profile/create` | 顾（名下） | 创建画像，可从对话抽取标签 | FR-201、FR-202 |
| GET | `/api/profile/{customer_id}` | 客（本人）、顾经（名下）、风、管 | 查询画像，Cache-Aside | FR-201 |
| PUT | `/api/profile/{customer_id}` | 顾（名下） | 增量更新标签 | FR-203 |
| GET | `/api/risk/questionnaire` | 全部 | 风评问卷 16 题 | FR-206 |
| POST | `/api/profile/{customer_id}/assessment` | 客（本人）、顾（名下） | 提交风评 | FR-207 |
| GET | `/api/profile/{customer_id}/assessment/history` | 客（本人）、顾经（名下）、风、管 | 风评历史 | FR-207 |
| POST | `/api/risk/suitability-check` | 客（本人）、顾经（名下）、风、管 | 适当性检查 | FR-208 |

别名：`POST /api/risk/assessment`（客户编号放在请求体里）等于 `POST /api/profile/{customer_id}/assessment`（OQ-07）。

**创建画像**

```json
// 请求
{"customer_id": 23,
 "fields": {"occupation": "退休教师", "annual_income": "96000", "total_assets": "1200000", "investment_experience": "3-5年"},
 "dialogue_text": "我不能接受本金亏损……"}
// data
{"customer_id": 23, "profile_version": 1,
 "extracted_tags": [{"tag": "risk_preference", "value": "保守", "source": "AI对话提取", "confidence": 0.6, "evidence": "我不能接受本金亏损"}]}
```

画像已存在时返回 400。`dialogue_text` 可选；传了就调用标签抽取（FR-202），`extracted_tags` 的五个字段就是 FR-202 的验收字段。理财顾问只能给自己名下（`advisor_id` 是本人）的客户创建画像，其他客户返回 403（D3 实现时定）。

**可选客户列表**（2026-12-07 加，给画像、图谱、风评、投顾等页面的客户下拉框用）：`GET /api/customer/list?keyword=&page=&page_size=`，权限码 `profile.view`。

```json
{"items": [{"customer_id": 239469, "name": "演示甲", "phone_tail": "5678", "risk_level_code": "C4", "has_profile": true}],
 "total": 12, "page": 1, "page_size": 20}
```

- 范围只认 Token：理财顾问是 `advisor_id` 为本人的客户，客户经理是 `manager_id` 为本人的客户，风控专员、管理员是全部客户；客户本人和内部员工返回 403。范围与 `policy._in_customer_scope`、NL2SQL 的 `resolve_row_scope` 一致，不另起一套。
- 员工看客户按 1.5 显示全名；手机号只给尾号 4 位，不返回证件号和完整手机号。
- `keyword` 按姓名或手机尾号模糊匹配，参数化查询；`page_size` 最大 50。按姓名排序。
- 还没有画像的客户：风控专员、管理员能看到（`has_profile=false`），顾问和经理名下按画像归属判定，所以看不到，新客户仍按客户编号建档（2.5 查询画像的 404 说明）。

**查询画像**：返回画像字段、正式风险等级（名称与代码）、问卷分、研判分、风评有效期、`need_manual_review`、有效标签列表。客户本人看不到研判分和冲突记录。没有画像时返回 404，`message` 为"请先完成风险测评"（FR-808）。理财顾问、客户经理（有 `profile.edit` 时）查询还没有画像的客户，在归属判定之前就返回 404，`message` 为"该客户还没有画像，请先创建"，前端据此显示"创建画像"按钮；客户不存在也是 404。有画像时仍按归属判定，不在名下返回 403（D9 改：原先无画像也是 403，顾问没法在界面上建档）。创建接口本来就允许这类员工给无画像客户建档，所以这里告诉他"还没有画像"不扩大可见范围。

**更新画像**

```json
{"fields": {"total_assets": "1250000"},
 "tags": [{"tag": "risk_preference", "content": "稳健", "source": "用户自述", "evidence": "可以接受小幅波动"}],
 "dialogue_text": null}
```

标签按冲突策略合并（FR-203）。返回 `{profile_version, applied: [...], rejected: [{tag, reason: "低置信不覆盖高置信"}], conflicts: [...]}`。被拒的标签也写入冲突记录，所以整体仍返回 200。更新后删除画像缓存，发布 `profile_update`。

**问卷**：`{questionnaire_version, questions: [{q: 1, title, dimension, options: [{key: "A", text}, ...]}]}`，不返回每个选项的分值。

**提交风评**

```json
// 请求（Idempotency-Key 可用 request_id 代替）
{"request_id": "c0a8…", "questionnaire_version": "v1", "answers": [{"q": 1, "a": "B"}, …共16项]}
// data
{"assessment_id": 88, "total_score": 18, "risk_level": "保守型", "risk_level_code": "C1",
 "valid_until": "2027-12-04", "formal_risk_level_code": "C1", "need_manual_review": false}
```

- 未答满 16 题、题号重复、选项不在 A–D，返回 400（FR-206）。
- 同一 `request_id` 再次提交，返回第一次的结果，不新增记录（FR-207）。
- `formal_risk_level_code` 是与画像研判等级比较后、更保守的那个（OQ-25），两者不一致时 `need_manual_review` 为 true。
- 客户还没有画像时，提交风评会在同一事务里自动建一条画像，把等级写上去（FR-808 的空画像客户走这条路径，D3 实现时定）。

**适当性检查**

```json
// 请求
{"customer_id": 23, "product_id": 7}
// data（code=1005）
{"is_suitable": false,
 "risk_level_match": {"customer_level": "C1", "max_allowed": "R1", "product_level": "R2"},
 "need_disclosure": false, "reason_code": "LEVEL_EXCEEDED", "rule_version": "v1-requirement"}
```

通过时 `code=200`、`is_suitable=true`。产品不存在返回 404；矩阵配置缺失返回 500。这两种情况都不会返回 `is_suitable=true`（FR-208）。

### 2.6 产品

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| GET | `/api/product/list` | 全部 | 列表，可按类型、风险等级、状态、关键字筛选 | 业务操作"产品查询"意图 |
| GET | `/api/product/{id}` | 全部 | 详情 | |
| POST | `/api/product/recommend` | 顾（名下）；风、管只读 | 推荐。"只读"指只看推荐结果，不能据此下单（风、管本来就没有申购权限） | FR-405、FR-406 |

**推荐**

```json
// 请求
{"customer_id": 23, "count": 3}
// data
{"customer_id": 23, "risk_level_code": "C1", "rule_version": "v1-requirement",
 "recommendations": [
   {"product_id": 3, "product_code": "F000003", "product_name": "XX货币A", "risk_level": "R1",
    "expected_return": "2.1500", "score": "0.82",
    "reasons": [{"text": "您的风险等级为保守型（C1），本产品为 R1", "profile_field": "risk_level_code", "value": "C1"}]}],
 "filtered_out": 41,
 "risk_alert_notice": null}
```

- 先过滤后排序。合格产品不足 `count` 时如实返回更少（FR-406）。
- 每条理由至少引用 1 个画像字段，`value` 取自画像（FR-406）。
- 客户有未结案（未处理、处理中）预警时带 `risk_alert_notice`（FR-803），按最高等级的一条写：有红色时为"该客户存在未结案的红色风控预警（编号 XXX），推荐仅供参考。"，否则为"该客户存在未结案的风控预警（编号 XXX，等级 X），推荐仅供参考。"。投顾对话里的推荐用同一口径（D9 统一）。
- 风评过期或缺失时返回 1005，`reason_code` 为 `ASSESSMENT_EXPIRED` 或 `ASSESSMENT_MISSING`，不出推荐（FR-209）。

### 2.7 业务操作

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| POST | `/api/operation/purchase` | 顾（名下） | 申购 | FR-503、FR-504 |
| POST | `/api/operation/redeem` | 顾（名下） | 赎回 | 同上 |
| POST | `/api/operation/transfer` | 经（名下） | 转账（转出） | 同上 |
| PUT | `/api/operation/contact` | 经（名下） | 更新联系信息 | FR-501 |
| POST | `/api/operation/confirm` | 原经办人 | 二次确认 | FR-504 |
| GET | `/api/operation/transaction/{transaction_no}` | 客（本人）、顾经（名下）、风、管 | 交易进度 | FR-109 |

后两个接口是本文新增的（第九节）。业务操作 Agent 的 8 种意图与接口的对应见第四节。

**申购**（请求头 `Idempotency-Key` 必填）

```json
// 请求
{"customer_id": 23, "product_id": 3, "amount": "10000.01"}
```

响应 `data` 有两种：

```json
// 需要二次确认（金额 > 1 万）
{"status": "pending_confirm",
 "pending_confirm": {"confirm_token": "b7e2…", "expires_at": "2026-12-04T14:35:00+08:00",
                     "summary": "为客户 陈** 申购 XX货币A（F000003）10,000.01 元"}}
// 直接受理（金额 ≤ 1 万），或确认之后
{"status": "accepted", "transaction_no": "T20261204…", "transaction_status": "待确认",
 "confirm_date": "2026-12-07", "work_order_no": "WO20261204…"}
```

- 处理顺序：授权 → 适当性 → 是否需要确认 → 受理（架构 4.4）。
- 金额 > 5 万的申购受理成功后发布 `large_transaction`（FR-505）。
- 适当性不通过返回 1005；不是名下客户返回 403。
- 金额低于产品起投金额返回 400。
- `transaction_status` 的"待确认"指 T+1 份额确认，不是二次确认（表设计 3.4）。

**赎回**：`{customer_id, product_id, shares}`。可赎回份额不足返回 400。份额 > 1 万份需要二次确认。不做适当性检查（FR-209）。受理时金额为空，份额确认后才有。

**转账**：`{customer_id, amount, counterparty_account, counterparty_name, counterparty_region}`，只做转出。金额 > 5 万需要二次确认。金额 > 5 万的成功转账发布 `large_transaction`（FR-505）。转账没有份额确认，受理成功即为"已确认"，工单同时关闭（表设计 3.4、3.8）。

**更新联系信息**：`{customer_id, phone?, email?, address?}`，至少填一项。写入后更新 `identity_changed_at`（RW-015），生成"信息变更"工单，返回掩码后的新值。

**确认** `POST /api/operation/confirm`

```json
{"confirm_token": "b7e2…"}
```

| 情况 | 返回 |
| --- | --- |
| 确认人就是经办人，令牌有效 | 200，`status=accepted`，内容同上 |
| 令牌过期、已被使用、已被同一会话的新操作替换 | 400"确认已失效，请重新发起" |
| 确认人不是经办人 | 403，令牌保留，经办人仍可确认 |
| 确认前再次检查适当性不通过 | 1005 |

确认接口不接受任何业务参数，执行时只用令牌里存下的参数，所以"确认后换参数"不可能发生（架构 4.4）。幂等键取 `confirm_token`。

对话入口的确认比"取会话最新令牌"更严（D6 实现时定）：本流程状态处于等确认、状态里的令牌等于会话最新令牌、请求带的令牌（如有）也等于它、会话归属是本人，四条都满足才调用 `OrderService.confirm`，否则返回"确认已失效"或"没有待确认"。所以换了话题之后，说"确认"或点旧按钮都不会执行。被丢下的旧令牌留在 Redis 里直到过期，期间 REST 确认接口仍可用它。

**取消**（2026-12-06 补）：对话里整句只表达取消（"取消""不办了""算了""撤销这笔"等，不经 LLM）时，进入子图的 cancel 节点：用 `ConfirmStore.revoke` 作废本流程正在等确认的令牌和本会话最新令牌（与确认一样先比对经办人，只能作废本人经办的），并清空本流程的跨轮状态，回复"已取消，本次没有办理任何业务"（`status=need_more_info`、`action` 为空）。之后再说"确认"或带旧令牌确认都不执行。没有正在办理的业务时回复"当前没有正在办理的业务，不需要取消"。前端确认卡片上的"取消"按钮会发这句话；卡片已过期时只作废本地卡片。

D6 实现时定的细节：
- `Idempotency-Key` 只允许字母、数字、下划线、连字符，最长 64 位；走二次确认的操作落库的幂等键是 `cf:` 加令牌，两者不会相撞。
- 同一幂等键用于不同的交易类型、客户或经办人时返回 400"幂等键已用于其他业务"；键相同而金额不同，仍返回第一次的流水。
- 幂等查重在授权之后、适当性之前：已受理的请求重试时，即使画像已变也能拿回原流水。
- 确认时先原子删除令牌，再做授权、适当性和份额冻结，之后任何一步不通过都要重新发起。
- REST 接口不带会话，"同一会话的新操作作废旧令牌"只在对话入口生效。
- 请求体可带 `user_id`，与登录用户不一致返回 403；金额、份额不接受浮点数。

**交易进度**：返回 `{transaction_no, transaction_type, product, amount, shares, status, trade_time, confirm_date, confirm_time}`。客户在客服对话里问"我的申购到哪一步了"，客服 Agent 调用的就是它（FR-109）。

### 2.8 风控

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| POST | `/api/risk/monitor` | 风、管 | 提交交易并监测 | FR-601、FR-602 |
| GET | `/api/risk/alerts` | 风、管 | 预警列表 | FR-605 |
| GET | `/api/risk/alert/{alert_id}` | 风、管 | 预警详情 | FR-605 |
| PUT | `/api/risk/alert/{alert_id}/handle` | 风 | 处置预警 | FR-605 |

**提交监测**

```json
// 请求：监测一笔已有交易
{"transaction_id": 512}
// 请求：提交一笔新交易并监测（需求 §4 Phase 4 的字段，另加规则需要的字段）
{"customer_id": 23, "transaction_type": "转账", "direction": "转入", "amount": "49999",
 "timestamp": "2026-12-04T02:15:00+08:00",
 "counterparty_account": "6222…", "counterparty_name": "某某", "counterparty_region": "中国",
 "fund_channel": "账户", "payer_name": null, "product_id": null}
// data
{"transaction_id": 513, "already_monitored": false,
 "hits": [{"rule_id": "RW-009", "rule_name": "交易金额刻意规避报告标准", "risk_level": "中高风险", "detail": "30天内第5笔49,999元"}],
 "alert": {"alert_id": 41, "alert_no": "ALT20261204000041", "alert_level": "yellow", "confidence": 0.65,
           "score": 0.4500,
           "score_detail": {"weights": {"severity": 0.45, "count": 0.45, "history": 0.1},
                            "factors": {"severity": {"risk_level": "中高风险", "raw": 0.75, "weighted": 0.3375},
                                        "count": {"hit_count": 1, "raw": 0.25, "weighted": 0.1125},
                                        "history": {"has_history": false, "raw": 0.0, "weighted": 0.0}},
                            "level": "yellow", "confidence": 0.65},
           "work_order_no": "WO20261204…"}}
```

- 新提交的交易写入流水表，`source=监测提交`。
- 同一交易再次提交，返回 `already_monitored: true` 和当时的结果，不重复产生预警。
- 没有命中时 `hits` 为空、`alert` 为 null。
- `alert_level` 对外用 `blue`、`yellow`、`red`，库内为"低/中/高"（表设计 3.7）。
- `score`/`score_detail` 是 OQ-59 的加权综合分，只用于解释证据强度；`alert_level` 仍按 OQ-03/OQ-26/OQ-27 判定，`confidence` 仍按等级固定 0.40/0.65/0.85。

**预警列表** 查询参数：`level`（blue/yellow/red）、`status`、`source`（规则命中/可疑意图）、`customer_id`、`date_from`、`date_to`，默认按级别从高到低、时间从新到旧。列表项为 `{alert_id, alert_no, customer (掩码), alert_type, alert_level, confidence, rule_ids, status, report_status, create_time}`。

**预警详情**：在列表字段之外，加 `trigger_detail`、`history_hits`、关联交易（掩码）、关联工单、`rule_version`、处置记录。文案统一用"待核查线索"（OQ-17）。

**处置**

```json
{"action": "confirm", "handle_result": "经核实为规避大额报告的拆分交易"}
```

| action | 状态变化 | 要求 |
| --- | --- | --- |
| `start` | 未处理 → 处理中 | 关联工单 待处理 → 处理中 |
| `confirm` | 未处理或处理中 → 已确认 | `handle_result` 必填；关联工单进入待审核 |
| `dismiss` | 未处理或处理中 → 已排除 | `handle_result` 必填；关联工单进入待审核 |
| `report` | 报送状态 未上报 → 模拟报送 | 只能在已确认之后；界面与回复都注明"模拟"（OQ-17） |

- 状态只能前进：已确认、已排除之后不能再改，非法操作返回 400、状态不变（FR-605）。
- 处置后从 `risk:alert:pending` 移除，发布 `work_order_change`。
- 可疑意图来源的预警没有关联工单，确认或排除时不动工单。

D7 实现时定的细节（`app/service/alert.py`、`app/ai/agents/risk.py`、`app/ai/workflows/risk_graph.py`）：
- **处置记录**：表上没有独立的处置记录，详情里的处置记录由 `handler_id`、`handle_result`、`handle_time` 还原，最多一条。
- **待办集合**：`start` 时就从 `risk:alert:pending` 移除，不等到终态。
- **处置即领取**：`start` 时关联工单分派给处置人本人；未 `start` 直接 `confirm`/`dismiss` 时，工单连走分派和提交两步进入待审核。工单已在待审核或更后则不动。`report` 不动工单、不发事件。
- **风控对话**：意图有查预警、处置预警、可疑上报三类；没说清动作的"处置这条预警"按 `confirm` 处理，缺结论时追问。回复全部用模板，不调 LLM 生成；风控对话不保存跨轮状态，追问后需在一句话里给齐编号。
- **业务操作里的可疑上报**：查到预警后做对象级授权，再调预警服务的 `report`。
- **已知显示问题**：全局银行卡掩码会把含 16 位以上连续数字的预警编号也遮住，回复正文里的编号可能显示为掩码，以结构化字段为准。

### 2.9 工单

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| POST | `/api/workorder` | 经（名下，投诉建议）、顾（名下，风评重做） | 创建工单 | FR-501 "工单创建" |
| GET | `/api/workorder/list` | 顾、经、风、管、客（仅本人名下，OQ-54） | 工单列表 | FR-606 |
| PUT | `/api/workorder/{id}` | 见下表 | 工单状态流转 | FR-606 |

**创建**：`{order_type, sub_type, customer_id, priority, biz_content}`。手工只能创建"投诉建议""风评重做"两类。其余工单由系统在业务发生时生成，手工创建返回 400：申购、赎回、转账、信息变更是业务留痕工单，业务完成时由系统账号自动关闭；可疑交易上报工单由风控监测生成（表设计 3.8）。

**列表范围**：顾问、客户经理看自己名下客户的工单和指派给自己的工单；风控专员看可疑交易上报工单；管理员看全部；客户只看本人名下（customer_id）的工单（OQ-54 修订 OQ-51，按原始需求“按 customer_id 查询客户所有工单历史”，员工代录的工单客户同样可见。客户可执行的动作天然只有 resubmit——审批类是管理员人物级判定、处理人类要求是当前处理人；resubmit 归属为提交人本人或客户本人名下工单）。

**状态流转**：请求体 `{action, handler_id?, note?}`。7 条合法迁移（需求 §3 状态图）：

| action | 迁移 | 操作人 | current_node |
| --- | --- | --- | --- |
| `assign` | 待处理 → 处理中 | 管理员或系统 | 初审 |
| `submit` | 处理中 → 待审核 | 当前处理人 | 复核 |
| `request_info` | 处理中 → 处理中 | 当前处理人 | 不变 |
| `approve` | 待审核 → 已完成 | 管理员 | 完成 |
| `reject` | 待审核 → 已驳回 | 管理员 | 不变 |
| `send_back` | 待审核 → 处理中 | 管理员 | 初审 |
| `resubmit` | 已驳回 → 待处理 | 提交人 | 初审 |

其他组合（如待处理直接到已完成）返回 400，状态不变。每次迁移追加 `flow_log` 并发布 `work_order_change`；创建工单也写第一条 `flow_log`（`action=create`）并发布一次（`old_status` 为空）。业务留痕工单已由系统关闭，对它们调用流转接口返回 400。

D6 实现时定的细节：操作人不合法返回 403 优先于迁移不合法的 400；`assign` 必须带 `handler_id`（启用中的员工），`send_back` 保留原处理人，`resubmit` 清空处理人；`approve`、`reject` 写 `reviewer_id`；状态更新带 `WHERE status=原状态`，并发下影响 0 行返回 400。

### 2.10 图谱

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| GET | `/api/graph/stats` | 顾、经、风、管 | 节点与关系计数 | FR-401 |
| GET | `/api/graph/visualization/{customer_id}` | 顾（名下）、风、管 | 客户四层子图 | FR-402 |

```json
// stats
{"nodes": {"Customer": 32, "Product": 50, "RiskLevel": 5, "Industry": 12, "Market": 4, "FundManager": 15},
 "relationships": {"INVESTS_IN": 131, "BELONGS_TO": 72, "MANAGED_BY": 35, "SUITABLE_FOR": 150, "HAS_RISK_LEVEL": 30, "LOCATED_IN": 12},
 "total_nodes": 118, "total_relationships": 430}
// visualization
{"nodes": [{"id": "c-23", "label": "陈**", "type": "Customer"}, {"id": "p-3", "label": "XX货币A", "type": "Product"}],
 "edges": [{"source": "c-23", "target": "p-3", "type": "INVESTS_IN"}]}
```

示例里的数字是种子数据的估算，实际以 Cypher 计数为准。Neo4j 不可用时返回 500，`message` 为"图谱服务不可用，无法判断行业穿透"。

### 2.11 管理

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| POST | `/api/admin/recalculate-confidence` | 管 | 手动触发置信度重算 | FR-706 |

返回 `{recalculated, expired, duration_ms}`。与每周日 03:00 的定时任务共用一把 Redis 锁，同时只能运行一次；已在运行时返回 400"重算正在进行"。

### 2.13 用户与角色管理

沿用后端基项目的用户、角色管理功能（基项目差异清单第八节 Q5），路径从 `/api/v1/users`、`/api/v1/roles` 改到 `/api/admin/` 下，只给管理员。

| 方法 | 路径 | 权限码 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/admin/users` | `system.user.view` | 用户列表（掩码），可按类型、岗位、状态筛选 |
| PUT | `/api/admin/users/{id}/roles` | `system.role.manage` | 替换用户的角色绑定。员工的内置角色必须与岗位一致，改岗位时同步改 `employee_role`（表设计 3.11） |
| GET | `/api/admin/roles` | `system.role.manage` | 角色列表 |
| POST | `/api/admin/roles` | `system.role.manage` | 新建非内置角色 |
| PATCH | `/api/admin/roles/{id}` | `system.role.manage` | 修改名称、备注、状态；内置角色不能停用 |
| PUT | `/api/admin/roles/{id}/permissions` | `system.role.manage` | 替换角色的权限 |
| GET | `/api/admin/permissions` | `system.role.manage` | 权限码列表，按模块分组 |

- 角色不提供删除接口，不用的角色改为"停用"。
- 管理操作的约束（D1 实现时补全）：
  - 每个用户恰好绑定一个内置角色：客户绑定 `customer`，员工绑定 4 个员工角色之一，且与岗位一致。
  - 停用的角色不能再绑定给用户。
  - 员工仍被其他数据引用时不能改岗位（`fin_customer_profile.advisor_id`、`manager_id`，`fin_risk_alert.handler_id`，`biz_work_order.reviewer_id`），否则巡检会出现类型不符。
  - 至少保留一个启用中的管理员。
  - 管理员角色必须保留 `system.role.manage`，否则没人能再改授权。
  - 内置角色不能改名。管理员不自动拥有全部权限，没有 `order.*` 这类客户业务权限（第三节）。
- 授权变更后删除相关用户的权限缓存 `perm:{user_id}`（表设计第八节），所以变更最迟在下一个请求生效。
- 改授权会影响 FR-503 的权限验收。验收用的是种子数据里的初始授权；演示前如果改过，用 `seed_data.py` 恢复。
- 所有授权变更都写审计日志（NFR-13）。

### 2.12 通知

| 方法 | 路径 | 角色 | 说明 | 需求 |
| --- | --- | --- | --- | --- |
| GET | `/api/notifications` | 全部员工 | 读取本人的通知，最近 100 条 | FR-803 |

浏览器前端没有推送通道，事件消费者写入的通知（架构 4.6）由页面轮询读取，建议间隔 15 秒。查询参数 `since`（ISO 时间）只返回之后的通知。返回 `[{type, title, customer (掩码), ref_id, create_time}]`，`type` 取 `risk_alert`、`suspicious_intent`、`work_order_change`。通知只是提醒，跨 Agent 场景的正确性不依赖它（架构 4.6）。

---

### 2.14 会话管理与调用链路（2026-12-07 新增，OQ-42）

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/chat/sessions?agent_type=&page=&page_size=` | 全部（仅本人） | 会话列表，按 `last_message_time` 倒序，不含已删除 |
| PATCH | `/api/chat/sessions/{session_id}` | 全部（仅本人） | 重命名，请求体 `{title}`，去掉首尾空白后 1–50 字 |
| DELETE | `/api/chat/sessions/{session_id}` | 全部（仅本人） | 软删除 |
| GET | `/api/chat/trace/{trace_id}` | 全部（仅本人） | 一轮对话的完整调用链路 |

- 所有接口只认 Token 里的用户：会话或链路不属于当前用户返回 403，不存在、已删除或链路已过期返回 404（NFR-11）。
- "新建对话"不调接口：前端本地生成 `session_id`，第一条消息归档时后端写入 `conversation_session`（表设计 3.12）。往已删除的会话发消息返回 404"会话已删除"。
- `GET /api/chat/session/{session_id}/history` 的每条助手消息加 `trace_id`，前端据此打开对应一轮的链路；会话已删除时返回 404。
- 每条助手消息另带 `payload`（OQ-45）：归档时 final 事件的结构化数据（`sql`、`query_result`、`recommendations`、`alerts` 等，不含 `confirm_token`），前端刷新后据此还原表格、图表等渲染；该轮归档早于 OQ-45 时为 `null`，前端退回纯文本。

**会话列表**

```json
{"items": [{"session_id": "9f1c…", "agent_type": "customer", "title": "基金申购后多久确认", "customer_id": null,
            "last_message_time": "2026-12-07 10:21:05", "turn_count": 3}],
 "total": 12, "page": 1, "page_size": 20}
```

**调用链路**

```json
{"trace_id": "8c2e…", "session_id": "9f1c…", "turn_no": 3, "agent_type": "customer",
 "started_at": "2026-12-07 10:21:03.120", "total_ms": 1830, "status": "success",
 "intent": {"name": "产品咨询", "confidence": 0.92},
 "degraded": [],
 "spans": [
   {"id": "s1", "parent_id": null, "name": "加载短期记忆", "kind": "memory", "start_ms": 0, "duration_ms": 12, "status": "success", "attrs": {"turns": 2, "tokens": 640}},
   {"id": "s2", "parent_id": null, "name": "意图识别", "kind": "intent", "start_ms": 12, "duration_ms": 410, "status": "success", "attrs": {"intent": "产品咨询", "confidence": 0.92}},
   {"id": "s3", "parent_id": "s2", "name": "LLM 调用", "kind": "llm", "start_ms": 15, "duration_ms": 402, "status": "success", "attrs": {"model": "主模型名", "role": "primary", "attempt": 1}},
   {"id": "s4", "parent_id": null, "name": "知识检索", "kind": "retrieval", "start_ms": 425, "duration_ms": 180, "status": "success",
    "attrs": {"collection": "product", "top_k": 5, "min_score": 0.65, "hits": [{"title": "个人理财产品手册", "score": 0.83, "source_id": 12}]}}
 ]}
```

- `kind` 取值：`memory`（短期记忆）、`intent`（意图识别）、`retrieval`（向量或关键词检索）、`graph`（图谱查询）、`llm`（LLM 调用，含主备与重试）、`tool`（工具调用）、`sql`（NL2SQL 生成与校验）、`guard`（授权、适当性、SQL 校验等判定结果）、`confirm`（二次确认）、`event`（事件发布）、`archive`（归档）、`node`（其他图节点）。
- `status`：`success`、`error`、`skipped`；整轮的 `status` 另有 `degraded`。
- `attrs` 先经 `core/mask.py` 脱敏；不放系统提示词原文、不放送给 LLM 的完整消息、不放密钥与令牌。`sql` 只有员工的数据分析会有。
- 链路存 Redis `trace:{trace_id}`，7 天（表设计第八节）。写链路失败只记日志，不影响回答。
- SSE 的 `meta` 和 `final` 事件都带 `trace_id`。

**实现与上面示例的差异**（2026-12-07 合并后核对）：
- 短期记忆 span 暂不提供 `turns`、`tokens`；没执行的节点不生成 span，所以 span 状态只有 `success`、`error`。
- 检索 span 的命中标题用 `mask_name` 遮罩（只留首字），因为标题里可能有人名而通用脱敏识别不了；另加 `keyword_fallback`。混合检索（OQ-43）在检索 span 下另有"关键词召回""融合"两个子 span，重排打开时还有"重排"。
- 会话编号如果长得像手机号等敏感号码，链路接口返回的 `session_id` 会被脱敏；授权判断用的是原值。
- 新会话的编号统一转小写（MySQL 比较不分大小写、Redis 键分）。SSE 的 `final` 在归档和链路写入完成后才发出，收到 `final` 就能查链路。
- 工具参数只记白名单字段；SQL 只保留已知视图和列名，字面值换成占位符。数值形状像手机号、卡号的会转成脱敏字符串，只有 `trace_id`、`session_id`、`user_id`、`source_id`、`product_ids` 这几个编号字段原样保留。
- LLM 流式调用的 span 跨越了 `yield`，期间新建的 span 可能挂在 LLM span 下面，只影响展示层级。

## 三、权限总表

按角色汇总第二节，"本人""名下"的含义同第二节。表中没列的组合一律 403。

| 接口 | 客 | 顾 | 经 | 风 | 管 |
| --- | --- | --- | --- | --- | --- |
| 客服对话、知识检索、问卷、产品列表与详情 | ✓ | ✓ | ✓ | ✓ | ✓ |
| 投顾对话 | | ✓ | | ✓ | ✓ |
| 数据分析对话 | | ✓ | ✓ | ✓ | ✓ |
| 业务操作对话 | | ✓ | ✓ | ✓ | |
| 风控对话 | | | | ✓ | ✓ |
| 画像查询、风评历史、适当性检查 | 本人 | 名下 | 名下 | ✓ | ✓ |
| 画像创建与更新 | | 名下 | | | |
| 提交风评 | 本人 | 名下 | | | |
| 产品推荐、图谱可视化 | | 名下 | | ✓（只读） | ✓（只读） |
| 申购、赎回 | | 名下 | | | |
| 转账、联系信息更新 | | | 名下 | | |
| 交易进度 | 本人 | 名下 | 名下 | ✓ | ✓ |
| 监测提交、预警查询 | | | | ✓ | ✓ |
| 预警处置、模拟报送 | | | | ✓ | |
| 工单创建 | | 名下，风评重做 | 名下，投诉建议 | | |
| 工单列表查看 | 本人名下 customer_id（OQ-54） | 名下+指派给自己 | 名下+指派给自己 | 仅可疑交易上报 | ✓ |
| 工单审核（approve、reject、send_back、assign） | | | | | ✓ |
| 知识库管理、置信度重算 | | | | | ✓ |
| 用户与角色管理 | | | | | ✓ |
| 图谱统计 | | ✓ | ✓ | ✓ | ✓ |
| 通知（本人） | | ✓ | ✓ | ✓ | ✓ |

- 风控专员和管理员能访问全部客户，但不能做申购、赎回、转账这类客户业务操作。
- **内部员工（经营分析，角色代码 `analyst`，OQ-38，2026-12-06 加）**：表里没有单列一栏，只有 4 个权限码，即 `chat.customer`（客服对话、知识检索、问卷、产品列表与详情）、`chat.analyst`（数据分析对话，只能查汇总，见架构 4.3）、`graph.stats`（图谱统计）、`notification.view`。它不在 `all`、`staff` 分组里，所以画像、风评、适当性检查、交易进度、推荐、图谱可视化、业务操作、工单、预警、知识库管理都是 403；凡是指向某个客户的对象级判定一律不在范围内。演示账号 `analyst_zhao`（赵思远），初始密码同其他测试账号。
- 推荐和图谱可视化对风控专员、管理员只读开放，便于核查。
- 经对话进入时，还要满足 Agent 的能力上限（架构 3.2、4.2）。例如管理员能进风控对话，但没有处置权限，在风控对话里只能查看预警。

---

## 四、业务操作 Agent 的 9 种意图

FR-501 的 8 种意图，加上 2026-12-08 新增的"工单查询"（OQ-49）共 9 种，各自落到一个接口（OQ-07：后 4 种归到已有模块的接口）。Function Calling 的工具定义直接由这些接口的请求模型生成，参数名一致。

| 意图 | 接口 | 角色（OQ-06） | 二次确认 |
| --- | --- | --- | --- |
| 申购 | `POST /api/operation/purchase` | 顾 | > 1 万元 |
| 赎回 | `POST /api/operation/redeem` | 顾 | > 1 万份 |
| 转账 | `POST /api/operation/transfer` | 经 | > 5 万元 |
| 信息更新 | `PUT /api/operation/contact` | 经 | 否 |
| 风评重做 | `POST /api/workorder`（`order_type=风评重做`） | 顾 | 否 |
| 产品查询 | `GET /api/product/list`、`GET /api/product/{id}` | 顾 | 否 |
| 可疑上报 | `PUT /api/risk/alert/{alert_id}/handle`（`action=report`） | 风 | 否 |
| 工单创建 | `POST /api/workorder` | 经 | 否 |
| 工单查询 | `GET /api/workorder/list` | 顾、经、风 | 否 |

- "风评重做"生成工单并提示客户重新答题，真正的风评由客户本人或顾问提交问卷完成。
- "可疑上报"需要指明是哪条预警，没指明时 Agent 追问。

D6 实现时定的细节（`app/ai/agents/operator.py`、`app/ai/workflows/operator/`）：
- **入口**：`/api/chat/operator` 是 `agent_type=operator` 的别名（2026-12-06 补上）。管理员和客户没有 `chat.operator`，在路由层就返回 403。
- **工具参数**：工具参数里客户、产品用 `customer_name`、`product_name`，LLM 不知道编号，由服务端解析成 ID。投诉建议工单的 `biz_content` 由 `description` 拼成 `{"description", "source": "业务操作对话"}`。其余参数名与业务接口的请求模型一致。
- **授权**：骨架只判 `chat.operator`，各意图的业务权限在子图里用 `policy.authorize` 判定，不通过时返回 `status=rejected`、`code=403`，HTTP 状态仍是 200。
- **产品查询权限**：暂借 `order.purchase`，只有理财顾问有，集中在 `tools.PRODUCT_QUERY_PERMISSION` 一处，待新增 `product.query` 后替换。
- **不编造参数**：金额、份额必须能在用户原话里找到出处（阿拉伯数字或中文数字，带"万""千"都算），找不到就视为编造、丢弃并追问。
- **跨轮状态**：存在 `session:{id}:meta` 的 `operator_state` 字段（JSON），包括正在办理的意图、已抽到的参数、正在追问的槽位、候选、本流程的确认令牌和 `user_id`；读出时 `user_id` 与当前用户不一致就当没有。
- **同名消歧**：同名客户最多取 20 人，逐个授权后列出前 10 位，候选显示掩码姓名和手机号后 4 位。查到但都不在名下时直接 403，不列候选。
- **幂等键**：对话里直接受理时，幂等键是 `op:{session_id}:{turn_no}`，超过 64 位时用会话 ID 的哈希。
- **可疑上报**：权限通过后返回 `status=rejected`、`code=null`，回复带上抽到的预警编号，说明风控模块上线后才能办理。
- **专有字段**：`action`、`params`（按字段掩码）、`status`、`pending_confirm`、`result`、`candidates`、`code` 总是齐全，不适用的为空。
- **流式输出**：SSE 的 `final` 事件会带上业务操作的 `pending_confirm`；其他 Agent 没有这个字段时为 null。
- **占位符还原**：真实评测中 DeepSeek 常把 `<CUST_2>` 写成 `CUST_2`，业务操作在还原前先补齐尖括号。转账收款方的户名不在客户表里，目前送 LLM 时是明文。

---

## 五、二次确认的两种入口

二次确认的状态都在 `OrderService`，对话和 REST 共用（架构 4.4）。

| 入口 | 发起 | 确认 |
| --- | --- | --- |
| REST | 业务接口返回 `status=pending_confirm` 和 `confirm_token` | `POST /api/operation/confirm` |
| 对话 | `/api/chat/operator` 返回同样的 `pending_confirm` | 再发一轮对话：说"确认"，或带上 `confirm_token` |

对话里说"确认"时，Agent 从会话元数据里取这个会话最新的令牌，先校验会话归属，再调用确认。同一会话发起新操作，旧令牌作废。沉默、超过 5 分钟、换人确认都不执行（OQ-29）。

---

## 六、事件载荷

Redis 频道 `event:{event_type}`，信封为需求 §6.5 的五个字段：`event_type`、`source_agent`、`payload`、`timestamp`、`trace_id`。`source_agent` 取 5 个 `agent_type` 之一，由领域服务或定时任务发布的事件取 `system`。6 类事件的载荷（OQ-09）如下，在代码里对应 `model/events.py` 的 Pydantic 模型。`event_key` 用于消费去重（架构 4.6）。

| event_type | 发布者 | payload 字段 | event_key |
| --- | --- | --- | --- |
| `risk_alert` | risk | `alert_id`、`alert_no`、`customer_id`、`alert_level`（blue/yellow/red）、`confidence`、`rule_ids`、`alert_source`、`transaction_ids` | `alert_id` |
| `profile_update` | advisor 或 system | `customer_id`、`updated_tags`、`risk_level_code`、`profile_version` | `customer_id` + `profile_version` |
| `work_order_change` | system | `order_id`、`work_order_no`、`order_type`、`customer_id`、`old_status`、`new_status`、`handler_id` | `order_id` + `new_status` + `flow_log` 序号 |
| `knowledge_update` | system | `knowledge_id`、`doc_key`、`knowledge_type`、`action`（add/update/delete）、`version` | `knowledge_id` + `action` |
| `large_transaction` | operator | `transaction_id`、`transaction_no`、`customer_id`、`transaction_type`、`amount`、`operator_id` | `transaction_id` |
| `suspicious_intent` | customer | `alert_id`（可疑意图记录）、`customer_id`、`session_id`、`topic`、`count` | `alert_id` |

- `risk_alert` 的规则字段按需求 §6.5 叫 `rule_ids`。需求 §4 Phase 4 写作 `trigger_rules`，不再使用这个名字。
- 金额在载荷里也是字符串。
- 载荷里只放编号和级别，不放姓名、证件号等个人信息，消费方需要时自己查库。

---

## 七、限制与防护

| 项 | 做法 | 依据 |
| --- | --- | --- |
| 参数校验 | Pydantic 模型校验类型、范围、枚举、长度，不合法返回 400 | FR-003 |
| SQL 注入 | 所有查询参数化；NL2SQL 走 AST 校验、只读库、只读账号（架构 4.3） | FR-302、FR-808 |
| 特殊字符与 XSS | `message` 原样保存（脱敏后），不拼接进任何查询。接口返回纯文本，不返回 HTML；Vue 前端用插值渲染，需要 Markdown 时先用 DOMPurify 净化（架构 3.4）。所有响应带 `X-Content-Type-Options: nosniff` | FR-808 |
| 越权 | 角色、Agent 能力上限、对象级范围三层判定（架构 4.2），拒绝都写审计 | NFR-11、NFR-12、NFR-13 |
| 文件上传 | 限制类型和大小，按内容判断类型，对象名由服务端生成 | FR-103 |
| 并发 | 10 个会话并发（OQ-32）。写操作靠幂等键和条件更新保证不重复 | FR-808 |
| 超时 | 单次请求总超时 30 秒；工具层超时见架构 4.12 | NFR-04 |
| 登录限流 | 沿用基项目的按 IP 限流，默认 60 秒内最多 30 次登录请求，超出返回 HTTP 429。阈值和开关放 `.env`，答辩现场需要时可关闭 | 基项目差异清单 Q6 |
| CORS | 不开放。Vue 页面和接口同源：开发时经 Vite 代理，演示时由 FastAPI 托管 `dist/`（架构 3.4）。如果以后必须跨域，只放行 `http://127.0.0.1:5173` 一个来源，并在 `Access-Control-Expose-Headers` 里加 `X-Trace-Id`、`X-Renewed-Token` | — |

---

## 八、需求覆盖核对

| 需求 | 接口 |
| --- | --- |
| FR-001、FR-005 | 2.1 |
| FR-003 | 1.2、1.3 |
| FR-006、NFR-08 | 1.5、2.3 |
| FR-101 至 FR-108 | 2.4、2.2 客服 |
| FR-109 | 2.7 交易进度 |
| FR-201 至 FR-209 | 2.5、2.6 推荐 |
| FR-301 至 FR-306 | 2.2 数据分析 |
| FR-401 至 FR-407 | 2.6 推荐、2.10、2.2 投顾 |
| FR-501 至 FR-507 | 2.7、第四节、第五节、2.2 业务操作 |
| FR-601 至 FR-606 | 2.8、2.9 |
| FR-702、FR-706 | 2.2 会话历史、2.11 |
| FR-801 至 FR-805 | 2.2、2.3、2.12、第六节 |
| FR-807 | 第十节（Vue 前端对接） |
| FR-804 端到端旅程 | 见下 |

**FR-804 旅程的每一步**（客户 A、B 各走一遍）：

| 步骤 | 接口 | 说明 |
| --- | --- | --- |
| 开户 | `POST /api/profile/create` | 本系统没有开户接口。客户账号按需求 §1.5 预置在 `sys_user` 里（初始密码 `Test@1234`），"开户"指为预置账号建立画像。答辩时说明 |
| 风评 | `GET /api/risk/questionnaire`、`POST /api/profile/{customer_id}/assessment` | |
| 咨询 | `POST /api/chat/customer` | |
| 申购 | `POST /api/operation/purchase`（或 `/api/chat/operator`）、`POST /api/operation/confirm` | |
| 持仓 | `GET /api/operation/transaction/{transaction_no}`、客服对话查持仓 | 份额确认后才进入持仓 |
| 风控触发 | `POST /api/risk/monitor` 或受理时的自动监测、`GET /api/risk/alerts` | |
| 工单处理 | `PUT /api/risk/alert/{alert_id}/handle`、`PUT /api/workorder/{id}` | 风控专员处置，管理员审核 |
| NFR-11 至 NFR-13 | 1.1、第三节、第七节 |

---

## 九、与需求接口清单的差异

| 类型 | 接口 | 说明 |
| --- | --- | --- |
| 补入（需求 §1.5） | `POST /api/auth/login` | §6.6 未列 |
| 补入（需求 §4） | `POST /api/profile/create`、`GET /api/risk/questionnaire`、`POST /api/risk/suitability-check`、`GET /api/risk/alert/{alert_id}`、`GET /api/graph/stats`、`GET /api/graph/visualization/{customer_id}`、`POST /api/admin/recalculate-confidence` | §4 正文有、§6.6 未列 |
| 别名 | `POST /api/risk/assessment` → `POST /api/profile/{customer_id}/assessment` | OQ-07 |
| 改动 | `GET /api/chat/stream` 改为两步调用的第二步，另增 `POST /api/chat/stream` | 消息不进 URL（架构 4.10） |
| 新增 | `POST /api/operation/confirm` | REST 入口的二次确认（架构 4.4） |
| 新增 | `GET /api/operation/transaction/{transaction_no}` | FR-109 的交易进度查询 |
| 字段 | `/api/chat` 请求加 `confirm_token`、`stream`；`user_id` 改为可选 | 第五节、2.3、NFR-11 |
| 字段 | 事件 `risk_alert` 统一用 `rule_ids` | 需求 §6.5 与 §4 Phase 4 不一致 |
| 错误码 | 1004 本期不返回 | 本期不拦截交易 |
| 不提供 | `POST /api/chat/risk` | §6.6 本来就没有，风控对话走统一入口 |
| 新增 | `GET /api/notifications` | Vue 前端读取跨 Agent 通知（2.12） |
| 新增 | `/api/admin/users`、`/api/admin/roles`、`/api/admin/permissions` | 沿用基项目的用户与角色管理（2.13，OQ-34） |
| 不提供 | `POST /api/auth/logout` | Token 无状态，前端删除 Token 即退出（1.4） |

---

## 十、Vue 前端对接

前端是 Vue 3 原型，在仓库根的 `frontweb/`。`src/api/index.js` 已经按统一响应格式封装了请求，目前走 Mock。对接后端时设 `VITE_USE_MOCK=false`。原型里的接口路径是按早期设想写的，和本文对不上，对接前要按下表改 `src/api/index.js`。

| 原型方法 | 原型的写法 | 本文的接口 |
| --- | --- | --- |
| `chatStream` | `request('/chat/stream', POST)`，按 JSON 解析 | `POST /api/chat/stream`，必须按流读取（2.3），不能走通用的 JSON 解析 |
| `chatHistory` | `GET /chat/history?session_id=` | `GET /api/chat/session/{session_id}/history` |
| `knowledgeList` | `GET /knowledge` | `GET /api/knowledge/list` |
| `knowledgeUpload` | `JSON.stringify(formData)` | `multipart/form-data`，不能设 `Content-Type: application/json`，让浏览器自动生成边界 |
| `knowledgeSearch` | `GET /knowledge/search?q=` | `POST /api/knowledge/search`，请求体 `{query, collection, top_k}` |
| `suitabilityCheck` | `POST /profile/suitability-check` | `POST /api/risk/suitability-check` |
| `products` | `GET /products` | `GET /api/product/list` |
| `recommend` | `GET /products/recommend?customer_id=` | `POST /api/product/recommend`，请求体 `{customer_id, count}` |
| `purchase`、`redeem`、`transfer` | `POST /business/*` | `POST /api/operation/purchase`、`redeem`、`transfer`，请求头带 `Idempotency-Key` |
| `riskHandle` | `POST /risk/alerts/{id}/handle` | `PUT /api/risk/alert/{alert_id}/handle`（单数 alert） |
| `workOrders` | `GET /work-orders` | `GET /api/workorder/list` |
| `workOrderUpdate` | `PATCH /work-orders/{id}` | `PUT /api/workorder/{id}`，请求体 `{action, handler_id?, note?}` |
| `graphVisualization` | `GET /graph/visualization?customer_id=` | `GET /api/graph/visualization/{customer_id}` |
| `logout` | `POST /auth/logout` | 删除，前端清 Token 即可（1.4） |
| `assessment` | 请求体只有 `answers` | 请求体 `{request_id, questionnaire_version, answers}` |

原型缺少、需要补上的调用：`POST /api/operation/confirm`、`PUT /api/operation/contact`、`GET /api/operation/transaction/{transaction_no}`、`GET /api/risk/questionnaire`、`GET /api/risk/alert/{alert_id}`、`POST /api/risk/monitor`、`POST /api/workorder`、`PUT /api/profile/{customer_id}`、`POST /api/profile/create`、`GET /api/profile/{customer_id}/assessment/history`、`GET /api/notifications`。

**请求层的通用改动**：

- Token 从 `localStorage` 改存 `sessionStorage`（架构 3.4）。
- 响应头有 `X-Renewed-Token` 时替换本地 Token（1.4）。
- `code` 为 403 时提示无权限，不跳转登录；只有 401 才清 Token 回登录页。
- 业务码 1001–1005 的 HTTP 状态是 200，判断成败要看 `code`，不能只看 `response.ok`（1.3）。
- 金额在响应里是字符串，展示时直接用，计算时用整数分或 decimal 库，不转成浮点再算。画图时才转成数字，只用于决定图形，不改表格里显示的值。

**对话结果的展示**（2026-12-05 开发者定）：Agent 的结构化字段由前端渲染成 Element 表格加 ECharts 图表（按需引入 `echarts/core`，组件 `components/EChart.vue`），后端只给数据、不给图表配置。持仓（客服、投顾共用 `holdings`）显示表格加市值占比环形图；投顾的 `industry_distribution` 画占比图；交易进度显示表格；数据分析结果是"首列分类加 1 列以上数值、2–30 行"时在表格上方加柱状图，可切换饼图，明细类结果只显示表格。
