"""应用配置：只从仓库根目录的 .env 和进程环境变量读取。

- .env 路径按本文件位置推出（backend/app/core/config → 仓库根），不依赖当前工作目录。
- 进程环境变量优先于 .env，测试和 init_db 的临时实例靠它覆盖连接参数。
- 密码类字段用 SecretStr，repr 和日志里不会出现明文。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/core/config/settings.py → parents[4] 是仓库根
REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_ROOT = REPO_ROOT / "backend"
# 默认读仓库根的 .env。需要从别的目录读取时（例如 git worktree 里没有 .env），
# 用环境变量 WEALTH_ENV_FILE 指向它
ENV_FILE = Path(os.environ.get("WEALTH_ENV_FILE") or REPO_ROOT / ".env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    # ---- 应用 ----
    APP_ENV: str = "development"
    APP_HOST: str = "127.0.0.1"
    APP_PORT: int = 8010

    # ---- 本机 MySQL（不在 Docker 里，架构 D-05）----
    MYSQL_HOST: str = "127.0.0.1"
    MYSQL_PORT: int = 3306
    MYSQL_DB: str = "wealth"
    MYSQL_RO_DB: str = "wealth_ro"
    APP_RW_USER: str = "app_rw"
    APP_RW_PASSWORD: SecretStr = SecretStr("")
    NL2SQL_RO_USER: str = "nl2sql_ro"
    NL2SQL_RO_PASSWORD: SecretStr = SecretStr("")
    # 管理员账号只给 scripts/init_db.py 用，应用不使用
    MYSQL_ADMIN_USER: str = "root"
    MYSQL_ADMIN_PASSWORD: SecretStr = SecretStr("")
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 10
    DB_POOL_RECYCLE_SECONDS: int = 3600
    # 只读账号每个连接的查询上限（表设计 4.2）
    NL2SQL_MAX_EXECUTION_MS: int = 3000

    # ---- 认证（API 1.4）----
    JWT_SECRET: SecretStr = SecretStr("")
    JWT_EXPIRE_HOURS: int = 24
    JWT_RENEW_THRESHOLD_HOURS: int = 12

    # ---- 登录限流（API 七、基项目差异清单 Q6）----
    LOGIN_RATE_LIMIT_ENABLED: bool = True
    LOGIN_RATE_LIMIT: int = Field(default=30, gt=0)
    LOGIN_RATE_WINDOW_SECONDS: int = Field(default=60, gt=0)

    # ---- 日志 ----
    LOG_DIR: Path = BACKEND_ROOT / "logs"
    LOG_LEVEL: str = "INFO"

    # ---- Redis ----
    REDIS_URL: str = "redis://127.0.0.1:6379/0"
    PERM_CACHE_TTL_SECONDS: int = 300
    EVENT_CONSUMER_ENABLED: bool | None = None

    # ---- Milvus ----
    MILVUS_URI: str = "http://127.0.0.1:19530"
    MILVUS_TOKEN: SecretStr = SecretStr("")

    # ---- Neo4j ----
    NEO4J_URI: str = "bolt://127.0.0.1:7687"
    NEO4J_USER: str = "neo4j"
    NEO4J_PASSWORD: SecretStr = SecretStr("")

    # ---- MinIO（与 Milvus 共用一个实例，按 bucket 分开，D-03）----
    MINIO_ENDPOINT: str = "127.0.0.1:9000"
    MINIO_ACCESS_KEY: SecretStr = SecretStr("")
    MINIO_SECRET_KEY: SecretStr = SecretStr("")
    MINIO_BUCKET: str = "wealth-docs"
    MINIO_SECURE: bool = False

    # ---- 健康检查 ----
    HEALTH_TIMEOUT_SECONDS: float = 2.0

    # ---- LLM（D-01 原为 DeepSeek 主、千问备；2026-12-08 开发者定改为只用百炼千问，DeepSeek 配置保留但不再使用）----
    DEEPSEEK_API_KEY: SecretStr = SecretStr("")
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
    DEEPSEEK_MODEL: str = "deepseek-chat"
    DASHSCOPE_API_KEY: SecretStr = SecretStr("")  # 千问备用模型与 Embedding 共用（D-02）
    DASHSCOPE_BASE_URL: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    BACKUP_LLM_MODEL: str = "qwen-plus"
    LLM_TEMPERATURE: float = 0.1  # 固定低温度，减少意图识别和抽取的随机性
    LLM_TIMEOUT_SECONDS: float = 20.0
    LLM_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0, 4.0)  # 主模型重试间隔，之后切备用（FR-806）

    # ---- Embedding 与 RAG（D-02，表设计第七节）----
    EMBEDDING_MODEL: str = "text-embedding-v3"
    RERANK_MODEL: str = "gte-rerank-v2"
    EMBEDDING_DIM: int = 1024
    EMBEDDING_TIMEOUT_SECONDS: float = 1.0  # 超时与 Milvus 故障同样处理，转关键词检索（架构 4.9）
    EMBEDDING_BATCH_SIZE: int = 10
    MILVUS_TIMEOUT_SECONDS: float = 2.0
    RAG_CHUNK_TOKENS: int = 512
    RAG_CHUNK_OVERLAP: int = 64

    # ---- 短期记忆（FR-106）----
    SESSION_TOKEN_BUDGET: int = 4096
    SESSION_IDLE_TTL_SECONDS: int = 1800
    SESSION_MAX_AGE_SECONDS: int = 86400

    # ---- 长期记忆镜像（FR-701，记忆架构设计三层记忆的长期层）----
    MEMORY_LONG_TERM_ENABLED: bool = True
    MEMORY_MILVUS_COLLECTION: str = "fin_memory_collection"
    MEMORY_MINIO_PREFIX: str = "memory"

    # ---- 画像缓存（FR-201，表设计第八节 profile:{customer_id}:v{version}）----
    PROFILE_CACHE_TTL_SECONDS: int = 7 * 86400

    # ---- 适当性（架构 4.1）----
    SUITABILITY_MATRIX_FILE: str = "suitability.yaml"  # 相对 app/config_data/

    # ---- GraphRAG 融合权重与推荐排序权重（架构 4.8）----
    WEIGHTS_FILE: str = "weights.yaml"  # 相对 app/config_data/

    @field_validator("LOG_DIR", mode="after")
    @classmethod
    def _resolve_log_dir(cls, value: Path) -> Path:
        """相对路径按 backend/ 解析，避免随启动目录变化。"""
        return value if value.is_absolute() else (BACKEND_ROOT / value).resolve()

    def require_jwt_secret(self) -> str:
        """取 JWT 密钥。没配或太短时直接报错，不用任何默认值顶替。"""
        secret = self.JWT_SECRET.get_secret_value()
        if len(secret) < 32:
            raise RuntimeError("JWT_SECRET 未配置或少于 32 个字符，请在仓库根目录 .env 中设置")
        return secret


@lru_cache
def get_settings() -> Settings:
    return Settings()
