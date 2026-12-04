"""集中注册路由。后续模块（chat、profile、risk …）按天加在这里。"""

from __future__ import annotations

from fastapi import FastAPI

from app.api import admin, auth, health


def register_routers(app: FastAPI) -> None:
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(admin.router)
