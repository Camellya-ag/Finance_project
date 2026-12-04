"""对话接口（API 2.2、2.3）。D2 由客服 Agent 任务实现。"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/chat", tags=["对话"])
