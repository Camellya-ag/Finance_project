# 智能财富管家 后端

FastAPI 单体应用，在宿主机上运行；MySQL 用本机安装的实例，Redis、Milvus、Neo4j、MinIO 用 Docker。
设计依据在仓库根的 `output/03-系统设计/`。

## 环境要求

| 组件 | 要求 | 说明 |
| --- | --- | --- |
| Python | 3.12 及以上 | 用 [uv](https://docs.astral.sh/uv/) 建虚拟环境 |
| MySQL | 本机安装的 8.0.17 及以上，已启动 | 不放进 Docker（架构 D-05）。应用只用 `wealth`、`wealth_ro` 两个库和 `app_rw`、`nl2sql_ro` 两个账号 |
| Docker | 能运行 `docker compose` | 起 Redis、Milvus（含 etcd）、Neo4j、MinIO |
| 外网与 Key | `DEEPSEEK_API_KEY`、`DASHSCOPE_API_KEY` | D2 接入 LLM 后需要 |

## 第一次启动

以下命令都在仓库根目录 `Finance_project/` 下执行（Windows 用 Git Bash）。

```bash
# 1. 配置：复制模板到仓库根目录的 .env，填写口令、JWT_SECRET、NEO4J_PASSWORD、MinIO 账号
cp backend/.env.example .env

# 2. 中间件（干净的机器上执行一次；已有这些容器的开发机跳过）
docker compose up -d

# 3. Python 依赖
uv venv --python 3.12 backend/.venv
cd backend
UV_PROJECT_ENVIRONMENT=.venv uv sync

# 4. 建库、建账号、写种子数据、逻辑外键巡检（用 .env 里的 MYSQL_ADMIN_USER / MYSQL_ADMIN_PASSWORD）
.venv/Scripts/python.exe scripts/init_db.py
#    库已存在时默认停止；--reset 会在确认后删除 wealth、wealth_ro 和两个应用账号再重建

# 5. 自检
.venv/Scripts/python.exe scripts/check_env.py

# 6. 启动（单 worker；--no-access-log 关掉会记录查询串的默认访问日志）
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8010 --no-access-log
```

启动后：

- `http://127.0.0.1:8010/api/health`：5 个组件的 up/down，HTTP 始终 200
- `http://127.0.0.1:8010/docs` 或 `/api/docs`：Swagger
- `POST /api/auth/login`：种子账号见下表，口令都是 `Test@1234`

| 账号 | 身份 |
| --- | --- |
| `advisor_li`、`advisor_zhou` | 理财顾问 |
| `manager_sun`、`manager_wu` | 客户经理 |
| `risk_qian` | 风控专员 |
| `admin` | 管理员 |
| `system` | 系统账号（禁用，不能登录） |
| `zhangxiaoming`、`wangjianguo`、`chenxiulan`、`liwei`、`zhaopeng` | 样例客户（2026-12-08 起删除 customer_a/customer_b，保留原始账号，OQ-50） |

种子数据可以重复执行，第二次不改任何行；演示前改过授权时，再跑一次 `scripts/seed_data.py` 即可恢复初始授权。

## 测试与检查

```bash
cd backend
.venv/Scripts/python.exe -m pytest          # 需要本机 MySQL（已建库并跑过种子）和 Redis
.venv/Scripts/ruff.exe check .
```

- 写库的测试都在一个外层事务里执行，结束时回滚，不留数据（自增 id 会跳号，属正常现象）。
- 测试用 Redis 的 15 号库（`TEST_REDIS_URL` 可改），只清理自己写的 `perm:*` 键。
- `test_entities_schema.py` 把 ORM 的每一列和 `information_schema` 对照；`test_seed_and_integrity.py`
  执行 `sql/03_integrity_check.sql`，33 行都应为 0。

## 配置

只读仓库根目录的 `.env`（路径按代码位置推出，与启动目录无关），进程环境变量优先。键的说明见 `backend/.env.example`。
口令类配置用 `SecretStr`，不会出现在日志里。

## 目录

```
backend/
├── app/
│   ├── main.py                应用入口：中间件、异常处理、路由；启动只校验连通性，不做 DDL
│   ├── router_registry.py     集中注册路由
│   ├── api/                   路由：auth、admin、health（后续：chat、profile、risk …）
│   ├── core/
│   │   ├── config/            settings.py（读仓库根 .env）
│   │   ├── database/          异步引擎与会话（app_rw / nl2sql_ro，每连接 SET time_zone='+08:00'）、Redis
│   │   ├── exceptions/        错误类型与全局异常处理（400 / 401 / 403 / 404 / 500，业务码 1001–1005 为 HTTP 200）
│   │   ├── logging/           info.log、error.log、audit.log，统一脱敏
│   │   ├── middleware/        trace_id、访问日志（不含查询串）、未捕获异常兜底、登录限流
│   │   ├── responses/         统一响应 {code, message, data, trace_id} 与分页
│   │   ├── security/          bcrypt 与 JWT、Principal、policy.authorize（三步授权）、权限缓存、审计
│   │   ├── storage/           MinIO 适配器（私有桶，删除即归档到 archive/）
│   │   └── mask.py            脱敏规则与送 LLM 的可还原占位符
│   ├── ai/                    Agent、LLM、记忆、NL2SQL、RAG、工具（D2 起）
│   ├── service/               领域服务：rbac、health（后续：suitability、order、risk_engine …）
│   ├── rules/                 风控规则（D7）
│   ├── model/                 entities.py（14 张表）、schemas.py、enums.py
│   ├── config_data/           permissions.yaml（权限码与初始授权，只作种子）
│   └── shared/
├── sql/                       01_schema.sql、02_readonly_and_accounts.sql、03_integrity_check.sql
├── scripts/                   init_db.py、seed_data.py、check_env.py
├── tests/
├── pyproject.toml  uv.lock  .env.example
```
