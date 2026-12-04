"""统一响应 {code, message, data, trace_id}（API 1.2）与分页结构。"""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field

from app.core.middleware.request_context import get_trace_id

T = TypeVar("T")


class ApiResponse(BaseModel, Generic[T]):
    model_config = ConfigDict(from_attributes=True)

    code: int = 200
    message: str = "success"
    data: T | None = None
    trace_id: str | None = Field(default_factory=get_trace_id)


class PageData(BaseModel, Generic[T]):
    """分页 data：{items, total, page, page_size}（API 1.1）。"""

    items: list[T]
    total: int
    page: int
    page_size: int


class PageParams:
    """分页查询参数：page 从 1 开始，page_size 默认 20、最大 100。"""

    def __init__(
        self,
        page: int = Query(1, ge=1, description="页码，从 1 开始"),
        page_size: int = Query(20, ge=1, le=100, description="每页条数，最大 100"),
    ) -> None:
        self.page = page
        self.page_size = page_size
        self.offset = (page - 1) * page_size


def ok(data: Any = None, message: str = "success") -> ApiResponse[Any]:
    return ApiResponse(code=200, message=message, data=data)


def error_body(code: int, message: str, data: Any = None) -> dict[str, Any]:
    """失败信封（异常处理器和中间件用）。"""
    return {"code": code, "message": message, "data": data, "trace_id": get_trace_id()}
