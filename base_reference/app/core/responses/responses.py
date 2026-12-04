# 导入用途说明
# datetime.datetime、timezone、timedelta：把响应里的时间收成东八区字符串。
# typing.Generic、TypeVar：信封和分页结构可以套任意业务数据类型。
# fastapi.Query：页码和每页条数来自查询参数，并限制取值范围。
# pydantic.BaseModel：递归处理响应模型时识别声明过的字段。
# scheme.base.ResponseModel：分页数据和信封可从对象属性读取，并继承出参配置。

"""统一 API 信封、分页结构与时间序列化。"""

from datetime import datetime, timezone, timedelta
from typing import Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel

from app.shared.types.base import ResponseModel

# 信封和分页里承载的业务数据类型。
T = TypeVar("T")


class PageParams:
    """列表查询依赖。页码从 1 开始，每页 1 到 100 条，并算出供 DAO 使用的偏移。"""

    def __init__(
        self,
        page: int = Query(1, ge=1, description="页码，从 1 开始"),
        size: int = Query(20, ge=1, le=100, description="每页条数"),
    ):
        """page、size 来自查询参数。offset 只给查询切片，不出现在对外字段里。"""
        self.page = page
        self.size = size
        self.offset = (page - 1) * size


class PageData(ResponseModel, Generic[T]):
    """对外分页体：总条数、页码、每页条数和当前页记录。字段名 page_size 与内部分页的 size 不同。"""

    total: int
    page: int
    page_size: int
    items: list[T]


class ApiResponse(ResponseModel, Generic[T]):
    """统一信封。成功时 data 为业务数据；异常处理写入失败信封时 data 为空。"""

    code: int = 200
    message: str = "ok"
    data: T | None = None


class Page(ResponseModel, Generic[T]):
    """内部/DTO 分页结构；对外响应请使用 PageData + ApiResponse。"""

    items: list[T]
    total: int
    page: int
    size: int

    @classmethod
    def of(cls, items: list[T], total: int, p: PageParams):
        """用本次请求的分页参数组装。页大小沿用调用方传入的 size，不在这里改页容量。"""
        return cls(items=items, total=total, page=p.page, size=p.size)

    @classmethod
    def at(cls, items: list[T], total: int, page: int, size: int):
        """页码和页大小已经算好、没有 PageParams 对象时使用。"""
        return cls(items=items, total=total, page=page, size=size)


def page_data_from_page(page: Page[T]) -> PageData[T]:
    """内部分页的 size 改名为对外的 page_size，记录列表原样搬过去。"""
    return PageData(total=page.total, page=page.page, page_size=page.size, items=page.items)


def format_datetime(value: datetime) -> str:
    """格式化成东八区的 YYYY-MM-DD HH:MM:SS。没有时区的值按北京时间理解，不按 UTC 补时区。"""
    beijing = timezone(timedelta(hours=8))
    if value.tzinfo is None:
        # 会话时区已是东八区，无时区的库内时间直接标成北京时间。
        value = value.replace(tzinfo=beijing)
    return value.astimezone(beijing).strftime("%Y-%m-%d %H:%M:%S")


def normalize_datetimes(value):
    """响应出口：datetime 收成北京时间字符串。date 保持原对象。"""
    if isinstance(value, datetime):
        return format_datetime(value)
    if isinstance(value, BaseModel):
        # 只走模型声明的字段，不把未声明属性带进响应。
        return {
            name: normalize_datetimes(getattr(value, name))
            for name in type(value).model_fields
        }
    if isinstance(value, dict):
        return {key: normalize_datetimes(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_datetimes(item) for item in value]
    if isinstance(value, tuple):
        return tuple(normalize_datetimes(item) for item in value)
    # date、数字、文本等保持原值，避免把日期再格式化成带时间的字符串。
    return value


def ok(data: T | None = None, *, code: int = 200, message: str = "ok") -> ApiResponse[T]:
    """成功信封。data 中的 datetime 在返回前收成北京时间字符串。"""
    return ApiResponse(code=code, message=message, data=normalize_datetimes(data))


def ok_page_from_page(page: Page[T], *, message: str = "ok") -> ApiResponse[PageData[T]]:
    """把内部分页套成对外的分页信封。"""
    return ok(page_data_from_page(page), message=message)
