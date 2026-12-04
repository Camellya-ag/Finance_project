# 导入用途说明
# fastapi.APIRouter、Depends：注册路由并注入 DeepSeekService。
# core.responses.ok：成功信封。
# scheme.deepseek.DeepSeekChatRequest、DeepSeekConfigData：请求与配置出参。
# service.deepseek_service.DeepSeekService、deepseek_service：转发 DeepSeek。

"""DeepSeek 对话接口。登录即可调用，不要求单独权限码。"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from app.core.exceptions.errors import BusinessError
from app.core.middleware.request_context import get_request_id
from app.core.responses.responses import ok
from app.modules.system.models_users import User
from app.core.security.security import get_current_user
from app.ai.agents.chat_agent.schemas import (
    ChatSessionCreateRequest,
    ChatSessionDetail,
    ChatSessionSaveRequest,
    ChatSessionSummary,
    DeepSeekChatRequest,
    DeepSeekChatResult,
    DeepSeekConfigData,
    LlmLogLinesData,
    MemorySettingsData,
    MemorySettingsPutRequest,
)
from app.ai.memory.short_term.chat_session_service import ChatSessionService, chat_session_service
from app.ai.llm.providers.deepseek import DeepSeekService, deepseek_service
from app.ai.llm.log_service import LlmLogService, llm_log_service
from app.ai.memory.env import memory_availability
from app.ai.memory.memory_service import MemoryService, memory_service

router = APIRouter(prefix="/deepseek", tags=["DeepSeek 会话"])


@router.get("/config", summary="DeepSeek 模型与参数配置")
async def deepseek_config(service: DeepSeekService = Depends(deepseek_service)):
    """返回可选模型与可调参数范围，供前端渲染设置面板。"""
    from app.ai.memory.fact_store import get_fact_store
    await get_fact_store().initialize()
    data: DeepSeekConfigData = service.get_config()
    return ok(data)


@router.get("/memory/settings", summary="读取记忆设置")
async def get_memory_settings(
    current_user: User = Depends(get_current_user),
    service: MemoryService = Depends(memory_service),
):
    data: MemorySettingsData = await service.get_settings(current_user.id)
    return ok(data)


@router.put("/memory/settings", summary="保存记忆设置")
async def put_memory_settings(
    body: MemorySettingsPutRequest,
    current_user: User = Depends(get_current_user),
    service: MemoryService = Depends(memory_service),
):
    data: MemorySettingsData = await service.put_settings(current_user.id, body)
    return ok(data)


@router.put("/memory/sessions/{session_id}", summary="登记会话记忆")
async def register_memory_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    service: MemoryService = Depends(memory_service),
):
    data = await service.register_session(current_user.id, session_id)
    return ok(data)


@router.get("/memory/sessions/{session_id}", summary="会话记忆登记状态")
async def get_memory_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    service: MemoryService = Depends(memory_service),
):
    data = await service.get_registry(current_user.id, session_id)
    return ok(data)


@router.delete("/memory/sessions/{session_id}", summary="清理会话记忆")
async def delete_memory_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    service: MemoryService = Depends(memory_service),
):
    data = await service.delete_session_memory(current_user.id, session_id)
    return ok(data)


@router.post("/memory/sessions/{session_id}/retry", summary="重试记忆任务")
async def retry_memory_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    service: MemoryService = Depends(memory_service),
):
    row = await service.get_registry(current_user.id, session_id)
    if row["status"] == "deleted" and row["cleanup_status"] == "failed":
        return ok(await service.delete_session_memory(current_user.id, session_id))
    raise BusinessError("原始任务内容已清理，请重新发送消息触发更新", status_code=409)


@router.get("/memories", summary="会话记忆与事实快照")
async def get_memories(
    session_id: str = Query(..., min_length=1, max_length=36),
    limit: int = Query(20, ge=1, le=100),
    cursor: str | None = Query(None),
    current_user: User = Depends(get_current_user),
    service: MemoryService = Depends(memory_service),
):
    data = await service.get_memories_page(
        current_user.id, session_id, limit=limit, cursor=cursor
    )
    return ok(data)


@router.delete("/memories/{memory_id}", summary="删除一条长期事实")
async def delete_memory_fact(
    memory_id: str,
    session_id: str = Query(..., min_length=1, max_length=36),
    current_user: User = Depends(get_current_user),
    service: MemoryService = Depends(memory_service),
):
    await service.delete_fact(current_user.id, session_id, memory_id)
    return ok(None)


@router.post("/chat", summary="DeepSeek 对话")
async def deepseek_chat(
    body: DeepSeekChatRequest,
    current_user: User = Depends(get_current_user),
    service: DeepSeekService = Depends(deepseek_service),
    memory: MemoryService = Depends(memory_service),
):
    """非流式返回统一信封；stream=true 时返回 text/event-stream（DeepSeek SSE 透传）。"""
    assembled_messages, memory_metadata = await memory.assemble_chat_messages(
        user_id=current_user.id,
        session_id=body.session_id,
        messages=body.messages,
        external_system_prompt=body.system_prompt,
        model=body.model,
        output_tokens=body.max_tokens,
    )
    chat_body = body.model_copy(update={"messages": assembled_messages})
    async def on_complete(result):
        await memory.complete_chat(user_id=current_user.id, session_id=body.session_id,
            messages=body.messages, reply=result.content, metadata=memory_metadata,
            request_id=get_request_id(), model=body.model)
    if body.stream:
        return StreamingResponse(
            service.iter_stream(chat_body, memory_metadata=memory_metadata, on_complete=on_complete),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    result: DeepSeekChatResult = await service.chat(chat_body, memory_metadata=memory_metadata)
    await on_complete(result)
    result = result.model_copy(update={"memory_metadata": memory_metadata})
    return ok(result)


@router.get("/logs/{request_id}", summary="按会话 ID 查看 LLM 原始日志")
def deepseek_llm_logs(
    request_id: str,
    service: LlmLogService = Depends(llm_log_service),
):
    """返回 logs/llm 目录中包含该 request_id 的原始行，不做解析。"""
    lines = service.get_lines_by_request_id(request_id)
    data = LlmLogLinesData(request_id=request_id, lines=lines)
    return ok(data)


@router.get("/sessions", summary="AI 会话列表")
async def list_chat_sessions(
    current_user: User = Depends(get_current_user),
    service: ChatSessionService = Depends(chat_session_service),
):
    data: list[ChatSessionSummary] = await service.list_sessions(current_user.id)
    return ok(data)


@router.post("/sessions", summary="创建 AI 会话")
async def create_chat_session(
    body: ChatSessionCreateRequest | None = None,
    current_user: User = Depends(get_current_user),
    service: ChatSessionService = Depends(chat_session_service),
):
    data: ChatSessionDetail = await service.create_session(current_user.id, body)
    return ok(data)


@router.get("/sessions/{session_id}", summary="AI 会话详情")
async def get_chat_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    service: ChatSessionService = Depends(chat_session_service),
):
    data: ChatSessionDetail = await service.get_session(current_user.id, session_id)
    return ok(data)


@router.put("/sessions/{session_id}", summary="保存 AI 会话")
async def save_chat_session(
    session_id: str,
    body: ChatSessionSaveRequest,
    current_user: User = Depends(get_current_user),
    service: ChatSessionService = Depends(chat_session_service),
):
    data: ChatSessionDetail = await service.save_session(current_user.id, session_id, body)
    return ok(data)


@router.delete("/sessions/{session_id}", summary="删除 AI 会话")
async def delete_chat_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    service: ChatSessionService = Depends(chat_session_service),
    memory: MemoryService = Depends(memory_service),
):
    # Preserve the session until its memory cleanup completes so a failed
    # cleanup can be retried instead of leaving inaccessible facts behind.
    await service.get_session(current_user.id, session_id)
    cleanup = await memory.delete_session_memory(current_user.id, session_id)
    if cleanup.get("cleanup_status") != "success":
        raise BusinessError("会话记忆清理未完成，请稍后重试删除", status_code=503)
    await service.delete_session(current_user.id, session_id)
    return ok(None)

