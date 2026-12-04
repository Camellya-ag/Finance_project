"""GET /api/health（API 2.1）：公开接口。进程能处理请求就返回 HTTP 200，data 里给 5 个组件状态。"""

from __future__ import annotations

from fastapi import APIRouter

from app.core.responses.responses import ApiResponse
from app.model.schemas import HealthData
from app.service.health import check_all

router = APIRouter(prefix="/api", tags=["系统"])


@router.get("/health", response_model=ApiResponse[HealthData], summary="健康检查")
async def health() -> ApiResponse[HealthData]:
    components, reasons = await check_all()
    status = "ok" if all(v == "up" for v in components.values()) else "degraded"
    return ApiResponse(data=HealthData(status=status, components=components, reasons=reasons))
