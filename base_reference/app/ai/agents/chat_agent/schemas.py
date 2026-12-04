# 导入用途说明
# pydantic.Field：可选生成参数的范围校验。
# typing.Literal：限制 message role 取值。
# scheme.base.RequestModel、ResponseModel：入参 forbid 多余字段；出参进 ok() 信封。

"""DeepSeek 对话入参、配置与成功响应 data 结构。"""

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from app.shared.types.base import RequestModel, ResponseModel

ChatStorageKind = Literal["localstorage", "mysql", "sqlite", "json"]

ALLOWED_DEEPSEEK_MODELS: frozenset[str] = frozenset(
    {"deepseek-chat", "deepseek-reasoner", "deepseek-flash", "deepseek-v4-pro"}
)


class ThinkingOption(RequestModel):
    type: Literal["enabled", "disabled"]


class ResponseFormat(RequestModel):
    type: Literal["text", "json_object"]


class StreamOptions(RequestModel):
    include_usage: bool = False


class DeepSeekChatMessage(RequestModel):
    """一条对话消息。"""

    role: Literal["system", "user", "assistant"]
    content: str


class DeepSeekChatRequest(RequestModel):
    """POST /api/v1/deepseek/chat 的请求体。"""

    messages: list[DeepSeekChatMessage]
    session_id: str | None = Field(default=None, max_length=36)
    system_prompt: str | None = Field(default=None, max_length=16000)
    model: str = "deepseek-chat"
    stream: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=393216)
    top_p: float | None = Field(default=None, gt=0, le=1)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    thinking: ThinkingOption | None = None
    reasoning_effort: Literal["none", "low", "high", "max"] | None = None
    response_format: ResponseFormat | None = None
    stop: str | list[str] | None = None
    stream_options: StreamOptions | None = None
    logprobs: bool | None = None
    top_logprobs: int | None = Field(default=None, ge=0, le=20)
    user_id: str | None = Field(default=None, max_length=512, pattern=r"^[A-Za-z0-9_-]+$")

    @model_validator(mode="after")
    def validate_options(self):
        if self.top_logprobs is not None and self.logprobs is not True:
            raise ValueError("top_logprobs 需要启用 logprobs")
        if self.stream_options is not None and not self.stream:
            raise ValueError("stream_options 仅可用于流式请求")
        if isinstance(self.stop, list) and (not 1 <= len(self.stop) <= 16 or any(not item for item in self.stop)):
            raise ValueError("停止序列须包含 1 至 16 个非空字符串")
        if self.stop == "":
            raise ValueError("停止序列不能为空")
        return self


class DeepSeekModelOption(ResponseModel):
    """可选模型。"""

    id: str
    label: str
    description: str


class DeepSeekParamOption(ResponseModel):
    """前端可调参数说明。"""

    key: str
    label: str
    min: float
    max: float
    step: float
    default: float


class DeepSeekConfigData(ResponseModel):
    """GET /api/v1/deepseek/config 的 data。"""

    models: list[DeepSeekModelOption]
    params: list[DeepSeekParamOption]
    default_model: str
    chat_storage: ChatStorageKind = "localstorage"
    memory_available: bool = False
    memory_unavailable_reason: str | None = None
    memory_context_modes: list[dict] | None = None
    memory_default_settings: dict | None = None


class DeepSeekTokenUsage(ResponseModel):
    """DeepSeek 返回的 token 统计。"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    prompt_cache_hit_tokens: int | None = None
    prompt_cache_miss_tokens: int | None = None
    prompt_tokens_details: dict | None = None
    completion_tokens_details: dict | None = None


class DeepSeekToolCallFlowStep(ResponseModel):
    """工具调用流程中的一步，供前端展示。"""

    index: int
    phase: Literal["upstream_request", "upstream_response", "tool_execution"]
    title: str
    description: str
    detail: dict | None = None


class ChatSessionMessage(RequestModel):
    """持久化的一条 UI 消息。"""

    role: Literal["user", "assistant"]
    content: str
    reasoning: str | None = None
    tool_call_flow: list[DeepSeekToolCallFlowStep] | None = None


class ChatSessionSummary(ResponseModel):
    id: str
    title: str
    updated_at: datetime
    message_count: int


class ChatSessionDetail(ChatSessionSummary):
    messages: list[ChatSessionMessage]
    model: str | None = None


class ChatSessionCreateRequest(RequestModel):
    model: str | None = None


class ChatSessionSaveRequest(RequestModel):
    title: str | None = Field(default=None, max_length=200)
    messages: list[ChatSessionMessage]
    model: str | None = None


class DeepSeekChatResult(ResponseModel):
    """一次对话成功后的 data。"""

    model: str
    content: str
    finish_reason: str | None = None
    usage: DeepSeekTokenUsage | None = None
    reasoning_content: str | None = None
    logprobs: dict | None = None
    tool_call_flow: list[DeepSeekToolCallFlowStep] | None = None
    memory_metadata: dict | None = None


MemoryPreset = Literal["default", "custom"]
MemoryContextMode = Literal["full", "sliding_window", "token_budget", "summary_recent"]
LongTermScope = Literal["user", "session"]


class MemorySettingsPutRequest(RequestModel):
    context_mode: MemoryContextMode = "full"
    window_turns: int = Field(default=10, ge=1, le=25)
    max_context_tokens: int = Field(default=8000, ge=2000, le=120000)
    summary_max_chars: int = Field(default=2000, ge=500, le=8000)
    long_term_enabled: bool = False
    long_term_scope: LongTermScope = "user"


class MemorySettingsData(ResponseModel):
    preset: MemoryPreset = "default"
    context_mode: MemoryContextMode = "full"
    window_turns: int = 10
    max_context_tokens: int = 8000
    summary_max_chars: int = 2000
    long_term_enabled: bool = False
    long_term_scope: LongTermScope = "user"
    settings_version: int = 0


class LlmLogLinesData(ResponseModel):
    """logs/llm 中与 request_id 匹配的原始行。"""

    request_id: str
    lines: list[str]
