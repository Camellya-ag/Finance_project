"""应用入口：创建应用、配置跨域、注册路由，启动时统一补建缺失的模型表。"""

from app.core.logging.logging_config import close_logging_handlers, setup_logging

setup_logging()

from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI as fastapi
from fastapi.middleware.cors import CORSMiddleware

from app.core.database import engine, init_db
from app.core.exceptions.handlers import register_exception_handlers
from app.core.middleware.access_log import register_access_log_middleware
from app.core.middleware.request_context_middleware import register_request_context_middleware
from app.core.middleware.request_limits import AuthRateLimit, UploadBodyLimit
from app.core.security.security import validate_production_settings
from app.core.storage.local import UploadSafetyHeaders, mount_local_uploads
from app.router_registry import register_routers

logger = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: fastapi):
    logger.info("=" * 50)
    logger.info("服务启动：base_fastapi_ai")
    logger.info("=" * 50)
    validate_production_settings()
    await init_db()

    yield
    logger.info("服务关闭：正在清理资源...")
    await engine.dispose()
    close_logging_handlers()


app = fastapi(
    lifespan=lifespan,
    title="base_fastapi_ai",
    description="FastAPI + 认证/RBAC + 文件存储 + AI（可作为新项目的后端基座）。",
    version="0.1.0",
)

register_access_log_middleware(app)

_cors_origins_raw = os.getenv("CORS_ORIGINS", "").strip()
if _cors_origins_raw:
    _cors_origins = [o.strip() for o in _cors_origins_raw.split(",") if o.strip()]
    _cors_credentials = True
else:
    _cors_origins = ["*"]
    _cors_credentials = False

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["*"],
)

register_exception_handlers(app)
register_routers(app)

app.add_middleware(UploadSafetyHeaders)
mount_local_uploads(app)
app.add_middleware(UploadBodyLimit)
app.add_middleware(AuthRateLimit)
register_request_context_middleware(app)


@app.get("/", tags=["系统信息"], summary="查看项目信息")
def root() -> dict[str, str]:
    return {"name": app.title, "version": app.version, "docs_url": "/docs"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        reload=True,
        access_log=False,
    )
