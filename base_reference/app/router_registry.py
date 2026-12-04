"""Register all API routers on the FastAPI application."""

from fastapi import Depends, FastAPI

from app.core.security.permissions import enforce_route_permission
from app.core.security.security import get_current_user
from app.modules.auth import router as auth_module
from app.modules.files import router as files_module
from app.modules.system import dev_router as dev_module
from app.modules.system import roles_router as roles_module
from app.modules.system import users_router as users_module
from app.ai.agents.chat_agent import router as deepseek_module


def register_routers(app: FastAPI) -> None:
    _auth_deps = [Depends(get_current_user), Depends(enforce_route_permission)]
    for module in (
        users_module,
        roles_module,
        files_module,
        deepseek_module,
        dev_module,
    ):
        app.include_router(module.router, prefix="/api/v1", dependencies=_auth_deps)

    app.include_router(roles_module.permissions_router, prefix="/api/v1", dependencies=_auth_deps)
    app.include_router(auth_module.router, prefix="/api/v1")
