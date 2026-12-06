"""读取当前员工的事件通知。"""

from datetime import datetime

from fastapi import APIRouter, Depends

from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.service.notifications import list_notifications

router = APIRouter(tags=["通知"])


@router.get("/api/notifications", response_model=ApiResponse[list[dict]], summary="读取本人通知")
async def notifications(
    since: datetime | None = None,
    principal: Principal = Depends(require_permission("notification.view")),
) -> ApiResponse:
    return ok(await list_notifications(principal.user_id, since))
