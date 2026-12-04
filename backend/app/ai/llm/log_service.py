# 导入用途说明
# pathlib.Path：定位 logs/llm 下的按日文件。
# core.errors.BusinessError：非法 request_id。
# core.request_context.is_valid_request_id：与 HTTP 头规则一致。

"""读取 logs/llm 下与 request_id 匹配的原始日志行（不做解析或改写）。"""

from pathlib import Path

from app.core.exceptions.errors import BusinessError
from app.core.config.paths import LOGS_DIR, PROJECT_ROOT
from app.core.middleware.request_context import is_valid_request_id

_LLM_LOG_DIR = LOGS_DIR / "llm"
# 限制单次查询的文件数、读取字节数和返回行数，避免日志查询无限扫描。
_MAX_LINES = 10_000
_MAX_FILES = 7
_MAX_BYTES = 8 * 1024 * 1024


class LlmLogService:
    def get_lines_by_request_id(self, request_id: str) -> list[str]:
        if not is_valid_request_id(request_id):
            raise BusinessError("无效的会话 ID", status_code=422)
        if not _LLM_LOG_DIR.is_dir():
            return []
        lines: list[str] = []
        log_files = sorted(_LLM_LOG_DIR.glob("*.log"), key=lambda p: p.name, reverse=True)[:_MAX_FILES]
        remaining = _MAX_BYTES
        for path in log_files:
            try:
                with path.open("rb") as file:
                    # 从文件末尾向前读取剩余额度，优先查询较新的日志。
                    file.seek(0, 2)
                    size = file.tell()
                    take = min(size, remaining)
                    file.seek(size - take)
                    content = file.read(take)
            except OSError:
                continue
            remaining -= take
            # 截断读取可能从半行开始，丢弃这一行，避免误匹配。
            if take < size:
                content = content.partition(b"\n")[2]
            for line in content.decode("utf-8", errors="replace").splitlines():
                # 仅精确比较日志格式中的 request_id 字段，不匹配正文中的子串。
                fields = line.split("|", 3)
                if len(fields) >= 3 and fields[2].strip() == request_id:
                    lines.append(line)
                    if len(lines) >= _MAX_LINES:
                        return lines
            if remaining <= 0:
                break
        return lines


def llm_log_service() -> LlmLogService:
    return LlmLogService()
