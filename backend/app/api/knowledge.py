"""知识库接口（API 2.4）。D2 由 RAG 任务实现。"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/knowledge", tags=["知识库"])
