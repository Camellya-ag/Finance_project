"""集中注册路由。后续模块（chat、profile、risk …）按天加在这里。"""

from __future__ import annotations

from fastapi import FastAPI

from app.api import (
    admin,
    auth,
    chat,
    customer,
    graph,
    health,
    knowledge,
    notification,
    operation,
    profile,
    risk,
    suitability,
    workorder,
)


def register_routers(app: FastAPI) -> None:
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(knowledge.router)
    app.include_router(chat.router)
    app.include_router(profile.router)
    app.include_router(customer.router)
    app.include_router(suitability.router)
    app.include_router(graph.router)
    app.include_router(operation.router)
    app.include_router(workorder.router)
    app.include_router(risk.router)
    app.include_router(notification.router)
