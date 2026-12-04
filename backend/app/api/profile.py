"""客户画像与风评接口（API 2.5）。D3 由画像与风评任务实现。

路径：/api/profile/*，以及 /api/risk/questionnaire、/api/risk/assessment（别名，OQ-07）。
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["客户画像与风评"])
