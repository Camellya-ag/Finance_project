"""适当性检查接口（API 2.5 POST /api/risk/suitability-check）。D3 由适当性任务实现。"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["适当性"])
