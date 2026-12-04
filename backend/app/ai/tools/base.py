"""工具调用协议（架构 4.12，功能设计 §8.2）。

每个工具继承 BaseTool，调用方只走 BaseTool.run：
- 请求带 tool_name、parameters、caller_agent、trace_id；
- 响应带 result、execution_time_ms、status（success / timeout / error / degraded）；
- 超时、耗时统计、异常归类只在这里实现一次，run 不向外抛业务异常（取消除外）。
- 每次调用的 {tool, status, execution_time_ms} 写入归档的 tool_calls（NFR-05），不含入参与结果。
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

logger = logging.getLogger("app.tools")


class ToolStatus(StrEnum):
    SUCCESS = "success"
    TIMEOUT = "timeout"
    ERROR = "error"
    DEGRADED = "degraded"


@dataclass(frozen=True)
class ToolRequest:
    tool_name: str
    parameters: dict[str, Any] = field(default_factory=dict)
    caller_agent: str = ""
    trace_id: str | None = None


@dataclass
class ToolResponse:
    result: Any = None
    execution_time_ms: int = 0
    status: ToolStatus = ToolStatus.SUCCESS
    error: str | None = None  # 只放异常类型名，不放异常正文，避免带出敏感信息
    degraded_reasons: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in (ToolStatus.SUCCESS, ToolStatus.DEGRADED)

    def to_call_record(self, tool_name: str) -> dict[str, Any]:
        return {"tool": tool_name, "status": str(self.status), "execution_time_ms": self.execution_time_ms}


@dataclass
class Degraded:
    """_execute 返回它表示"拿到了结果，但走了降级路径"。"""

    result: Any
    reasons: list[str] = field(default_factory=list)


class BaseTool(ABC):
    name: str = ""
    timeout_seconds: float = 5.0

    @abstractmethod
    async def _execute(self, parameters: dict[str, Any]) -> Any:
        """子类实现。返回结果，或返回 Degraded 表示降级。"""

    async def run(self, request: ToolRequest) -> ToolResponse:
        start = time.perf_counter()
        status = ToolStatus.SUCCESS
        result: Any = None
        error: str | None = None
        reasons: list[str] = []
        try:
            async with asyncio.timeout(self.timeout_seconds):
                out = await self._execute(request.parameters)
            if isinstance(out, Degraded):
                result, reasons, status = out.result, list(out.reasons), ToolStatus.DEGRADED
            else:
                result = out
        except TimeoutError:
            status, error = ToolStatus.TIMEOUT, "TimeoutError"
        except Exception as exc:  # noqa: BLE001 - 工具失败由调用方按状态处理
            status, error = ToolStatus.ERROR, type(exc).__name__
            logger.warning("工具 %s 失败: %s trace_id=%s", self.name, error, request.trace_id)
        elapsed = int((time.perf_counter() - start) * 1000)
        return ToolResponse(
            result=result, execution_time_ms=elapsed, status=status, error=error, degraded_reasons=reasons
        )
