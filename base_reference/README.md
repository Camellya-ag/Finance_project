# base_fastapi_ai

从 [student_system-master](../student_system-master) 裁剪的 **FastAPI 后端基座**：异步 MySQL（SQLAlchemy 2）、JWT 与 Cookie 认证、RBAC、多后端文件存储、以及 AI 对话 / Mem0 长期记忆等能力。**不包含**学生、成绩等业务域模块。

## 技术栈

- Python 3.12、FastAPI、Uvicorn、Pydantic v2、asyncmy + SQLAlchemy 2（异步）

## 快速开始

```powershell
cd path\to\base_fastapi_ai
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r config\requirements.txt
copy .env.example .env
# 编辑 .env：至少填写 DB_*；默认库名示例为 base_fastapi_ai，请在 MySQL 中先建库
.\.venv\Scripts\python.exe -m app.main
```

浏览器打开 `http://127.0.0.1:8000/docs`。

也可用：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

## 配置说明

- **`.env`**：从 [`.env.example`](.env.example) 复制；含数据库、上传存储、`CHAT_STORAGE`、DeepSeek / Mem0 等。
- **密钥**：DeepSeek 等密钥可放在 `key/` 下（见 `.gitignore`），路径多在代码或 README 中约定为 `key/deepseek.key` 等。
- **Mem0 / 向量**：默认数据目录 `MEM0_DATA_DIR`（如 `data/memory/mem0`）；**勿**多进程共用同一目录（见原项目 README 中 Mem0 说明）。

## 路由范围

已注册模块大致包括：`/api/v1/auth`、`/api/v1/users`、`/api/v1/roles`、`/api/v1/permissions`、`/api/v1/files`、`/api/v1/deepseek/*`、`/api/v1/dev/weather`。权限规则见 [`app/core/security/rbac_catalog.py`](app/core/security/rbac_catalog.py)。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

部分集成测试需要可用的 MySQL 与 `.env`（与 [`tests/modules/test_rbac_access.py`](tests/modules/test_rbac_access.py) 一致）。

## Agent 文档

仓库根目录 [`AGENTS.md`](AGENTS.md) 与本项目 [`.agents/skills/base-fastapi-ai/SKILL.md`](.agents/skills/base-fastapi-ai/SKILL.md)。

## 许可与来源

本仓库代码自 student_system-master 派生并按基座范围裁剪；沿用原项目的依赖与结构约定。
