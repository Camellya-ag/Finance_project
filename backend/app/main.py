"""FastAPI 入口。

启动：在 backend/ 下执行
    .venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
（Uvicorn 只跑 1 个 worker，D-04；--no-access-log 关掉带查询串的默认访问日志，架构 4.10）

启动时只校验连通性（SELECT 1），不做任何 DDL：没有 create_all，也没有 ALTER（架构五）。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse

from app.core.config import get_settings
from app.core.database import check_connectivity, close_redis, dispose_engines, get_engine, get_ro_engine
from app.core.exceptions.handlers import register_exception_handlers
from app.core.logging.logging_config import close_logging_handlers, setup_logging
from app.core.middleware.request_limits import LoginRateLimit
from app.core.middleware.trace import TraceIdMiddleware
from app.router_registry import register_routers

logger = logging.getLogger("app")

OPENAPI_URL = "/openapi.json"


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    s.require_jwt_secret()  # 没配密钥直接启动失败，不用默认值
    for label, engine in (("app_rw → wealth", get_engine()), ("nl2sql_ro → wealth_ro", get_ro_engine())):
        try:
            await check_connectivity(engine)
            logger.info("数据库连通: %s", label)
        except Exception as exc:  # noqa: BLE001 - 连不上也继续启动，由 /api/health 报告 down
            logger.error("数据库连接失败: %s (%s)", label, type(exc).__name__)
    yield
    await dispose_engines()
    await close_redis()
    close_logging_handlers()


def create_app() -> FastAPI:
    s = get_settings()
    setup_logging(s.LOG_DIR, s.LOG_LEVEL)
    app = FastAPI(
        title="智能财富管家 API",
        version="0.1.0",
        docs_url="/docs",
        redoc_url=None,
        openapi_url=OPENAPI_URL,
        lifespan=lifespan,
    )

    @app.get("/api/docs", include_in_schema=False)
    async def api_docs() -> HTMLResponse:
        return get_swagger_ui_html(openapi_url=OPENAPI_URL, title="智能财富管家 API")

    register_exception_handlers(app)
    register_routers(app)
    # add_middleware 后加的在外层：TraceId 最外层，限流响应也带 X-Trace-Id
    app.add_middleware(
        LoginRateLimit,
        limit=s.LOGIN_RATE_LIMIT,
        window=s.LOGIN_RATE_WINDOW_SECONDS,
        enabled=s.LOGIN_RATE_LIMIT_ENABLED,
    )
    app.add_middleware(TraceIdMiddleware)
    # 不加 CORSMiddleware：前端与接口同源（API 七）
    return app


app = create_app()
