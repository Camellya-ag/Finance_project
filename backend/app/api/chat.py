"""对话接口（API 2.2、2.3，FR-801、FR-805）。

- POST /api/chat            统一入口，按 agent_type 路由；stream=true 时只返回 stream_id（两步流的第一步）
- POST /api/chat/customer   客服别名（等于 agent_type=customer）
- POST /api/chat/analyst    数据分析别名（等于 agent_type=analyst，顾问、经理、风控、管理员）
- POST /api/chat/advisor    投顾别名（等于 agent_type=advisor，顾问、风控、管理员；顾问只能问名下客户）
- POST /api/chat/stream     直接返回 SSE（前端用 fetch 读 ReadableStream）
- GET  /api/chat/stream     两步流的第二步：凭 stream_id 拉流，60 秒内有效、只能用一次、绑定发起人
- GET  /api/chat/session/{session_id}/history  会话历史，仅所有者

身份只取自 Token；请求体里的 user_id 只做一致性校验，不一致 403。会话第一次出现时归属当前用户，之后他人使用 403。
SSE 事件：meta、delta（按句缓冲并脱敏）、final、error，最后固定 `data: [DONE]`。
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.agents.base import AgentBase, AgentRequest
from app.ai.agents.registry import AGENT_LABELS, LABEL_TO_AGENT, get_agent
from app.ai.memory.short_term import get_short_term_memory
from app.ai.streaming import SentenceBuffer, sse_event
from app.ai.tracing import restore_identifiers
from app.core.database import get_db, get_redis
from app.core.exceptions import AppError, BadRequestError, ForbiddenError, NotFoundError, UnauthorizedError
from app.core.mask import mask_text
from app.core.middleware.request_context import get_trace_id
from app.core.responses.responses import PageData, PageParams, ok
from app.core.security.policy import CustomerResource, authorize
from app.core.security.principal import Principal, get_principal, principal_from_user
from app.model.entities import ConversationArchive, ConversationSession, SysUser
from app.model.enums import USER_STATUS_ACTIVE

logger = logging.getLogger("app.api.chat")

router = APIRouter(prefix="/api/chat", tags=["对话"])

STREAM_TTL_SECONDS = 60
SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
AgentType = Literal["customer", "advisor", "risk", "analyst", "operator"]
_TZ = timezone(timedelta(hours=8))

_optional_bearer = HTTPBearer(auto_error=False)


def stream_key(stream_id: str) -> str:
    return f"stream:{stream_id}"


class ChatRequest(BaseModel):
    agent_type: AgentType | None = Field(default=None, description="统一入口必填")
    session_id: str = Field(pattern=SESSION_ID_PATTERN, description="客户端生成的 UUID")
    message: str = Field(min_length=1, max_length=2000)
    customer_id: int | None = Field(default=None, ge=1)
    confirm_token: str | None = Field(default=None, max_length=128)
    stream: bool = False
    context: dict[str, Any] | None = None
    user_id: str | int | None = Field(default=None, description="只做一致性校验")

    @field_validator("message")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("消息不能为空")
        return v


class StreamStarted(BaseModel):
    stream_id: str
    expires_in: int = STREAM_TTL_SECONDS


class HistoryItem(BaseModel):
    turn_no: int
    role: str
    agent_type: str
    content: str
    intent: str | None = None
    create_time: str
    trace_id: str | None = None
    # 助手消息的 final 结构化数据（表格、图表、推荐等），供前端刷新后还原渲染；老归档行为 None
    payload: dict[str, Any] | None = None


class SessionTitle(BaseModel):
    title: str


async def _owned_session(session_id: str, principal: Principal, db: AsyncSession) -> ConversationSession:
    if not re.fullmatch(SESSION_ID_PATTERN, session_id):
        raise BadRequestError("session_id 格式不正确")
    session = await db.scalar(select(ConversationSession).where(ConversationSession.session_id == session_id))
    if session is None or session.is_deleted:
        raise NotFoundError("会话不存在")
    if session.user_id != principal.user_id:
        raise ForbiddenError("会话不属于当前用户")
    return session


# ---------------------------------------------------------------------------
# 公共校验
# ---------------------------------------------------------------------------
async def _prepare(
    body: ChatRequest, agent_type: str | None, principal: Principal, db: AsyncSession
) -> tuple[AgentBase, AgentRequest]:
    """路由、角色级授权、user_id 核对、会话归属。顺序固定，任何一步失败都不进入 Agent。"""
    if agent_type is None:
        raise BadRequestError("统一入口必须指定 agent_type")
    agent = get_agent(agent_type)  # 未上线的 Agent：400 "该 Agent 尚未上线"
    await authorize(principal, agent.entry_permission, db=db)
    if body.user_id is not None and str(body.user_id) != str(principal.user_id):
        raise ForbiddenError("user_id 与登录用户不一致")
    if body.customer_id is not None:
        # 进入 Agent（会先归档用户消息）之前核对客户：不存在 404，不在本人范围 403，避免归档里出现孤儿或越权引用
        exists = await db.scalar(
            select(SysUser.id).where(SysUser.id == body.customer_id, SysUser.user_type == "CUSTOMER")
        )
        if exists is None:
            raise NotFoundError("客户不存在")
        await authorize(principal, agent.entry_permission, CustomerResource(body.customer_id), db=db)
    session = await db.scalar(select(ConversationSession).where(ConversationSession.session_id == body.session_id))
    if session is not None:
        if session.is_deleted:
            raise NotFoundError("会话已删除")
        if session.user_id != principal.user_id:
            raise ForbiddenError("会话不属于当前用户")
        body.session_id = session.session_id
    else:
        # MySQL 的会话编号不区分大小写，Redis 键区分；新会话统一小写，旧会话沿用数据库中的原值。
        body.session_id = body.session_id.lower()
    await get_short_term_memory().ensure_session(body.session_id, principal.user_id, db)
    return agent, AgentRequest(
        session_id=body.session_id,
        message=body.message,
        principal=principal,
        customer_id=body.customer_id,
        context=body.context,
        confirm_token=body.confirm_token,
        trace_id=get_trace_id(),
    )


async def _chat_json(body: ChatRequest, agent_type: str | None, principal: Principal, db: AsyncSession):
    agent, areq = await _prepare(body, agent_type, principal, db)
    if body.stream:
        # 两步流第一步：暂存请求体，返回 stream_id。这里不调用 Agent，也不写归档
        stream_id = uuid.uuid4().hex
        payload = {
            "user_id": principal.user_id,
            "agent_type": agent.name,
            "body": body.model_dump(exclude={"stream"}),
        }
        await get_redis().set(stream_key(stream_id), json.dumps(payload, ensure_ascii=False), ex=STREAM_TTL_SECONDS)
        return ok(StreamStarted(stream_id=stream_id))
    reply = await agent.handle(areq, db)
    return ok(reply.to_data())


# ---------------------------------------------------------------------------
# SSE
# ---------------------------------------------------------------------------
async def _sse_body(agent: AgentBase, areq: AgentRequest, db: AsyncSession) -> AsyncIterator[bytes]:
    buf = SentenceBuffer()
    try:
        async for ev in agent.handle_stream(areq, db):
            if ev.type == "meta":
                yield sse_event("meta", ev.data)
            elif ev.type == "delta":
                for piece in buf.feed(ev.data):
                    yield sse_event("delta", {"text": piece})
            elif ev.type == "final":
                for piece in buf.finish():
                    yield sse_event("delta", {"text": piece})
                data = ev.data.to_data()
                # 业务操作的待确认信息（confirm_token 等）在 extras 里，保留；其他 Agent 没有时补成 None
                data.setdefault("pending_confirm", None)
                yield sse_event("final", data)
    except AppError as exc:
        payload: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if isinstance(exc.data, dict) and "reply" in exc.data:
            payload["reply"] = exc.data["reply"]
        yield sse_event("error", payload)
    except Exception:  # noqa: BLE001 - 流已经开始，只能用 error 事件告知
        logger.exception("SSE 流处理失败")
        yield sse_event("error", {"code": 500, "message": "服务内部错误"})
    yield sse_event(None, "[DONE]")


def _sse_response(body: AsyncIterator[bytes]) -> StreamingResponse:
    return StreamingResponse(
        body,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _optional_principal(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
    db: AsyncSession = Depends(get_db),
) -> Principal | None:
    if credentials is None:
        return None
    return await get_principal(response, credentials, db)


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------
@router.post("", summary="统一对话入口（按 agent_type 路由）")
async def chat(body: ChatRequest, principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)):
    return await _chat_json(body, body.agent_type, principal, db)


@router.post("/customer", summary="客服对话（agent_type=customer 的别名）")
async def chat_customer(
    body: ChatRequest, principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
):
    return await _chat_json(body, "customer", principal, db)


@router.post("/analyst", summary="数据分析对话（agent_type=analyst 的别名）")
async def chat_analyst(
    body: ChatRequest, principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
):
    return await _chat_json(body, "analyst", principal, db)


@router.post("/advisor", summary="投顾对话（agent_type=advisor 的别名）")
async def chat_advisor(
    body: ChatRequest, principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
):
    return await _chat_json(body, "advisor", principal, db)


@router.post("/operator", summary="业务操作对话（agent_type=operator 的别名）")
async def chat_operator(
    body: ChatRequest, principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
):
    return await _chat_json(body, "operator", principal, db)


@router.post("/stream", summary="流式对话（直接返回 SSE）")
async def chat_stream(
    body: ChatRequest, principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
):
    agent, areq = await _prepare(body, body.agent_type or "customer", principal, db)
    return _sse_response(_sse_body(agent, areq, db))


@router.get("/stream", summary="两步流的拉流端（stream_id 单次有效、60 秒、绑定发起人）")
async def chat_stream_by_id(
    stream_id: str = Query(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
    caller: Principal | None = Depends(_optional_principal),
    db: AsyncSession = Depends(get_db),
):
    r = get_redis()
    raw = await r.get(stream_key(stream_id))
    if raw is None:
        raise NotFoundError("stream_id 不存在或已过期")
    payload = json.loads(raw)
    owner_id = int(payload["user_id"])
    # 带了 Token 就必须是发起人；不带 Token（浏览器原生 EventSource）凭 stream_id 本身访问
    if caller is not None and caller.user_id != owner_id:
        raise ForbiddenError("stream_id 不属于当前用户")
    # 先校验、再消费：别人带错 Token 不会烧掉发起人的 stream_id；DEL 返回 0 说明已被别的请求用掉
    if await r.delete(stream_key(stream_id)) != 1:
        raise NotFoundError("stream_id 不存在或已过期")

    principal = caller
    if principal is None:
        user = await db.get(SysUser, owner_id)
        if user is None or user.status != USER_STATUS_ACTIVE:
            raise UnauthorizedError("登录已失效，请重新登录")
        principal = principal_from_user(user)
    body = ChatRequest.model_validate(payload["body"])
    agent, areq = await _prepare(body, payload["agent_type"], principal, db)
    return _sse_response(_sse_body(agent, areq, db))


@router.get("/sessions", summary="会话列表")
async def list_sessions(
    agent_type: AgentType | None = None,
    page: PageParams = Depends(),
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
):
    conditions = [ConversationSession.user_id == principal.user_id, ConversationSession.is_deleted == 0]
    if agent_type:
        conditions.append(ConversationSession.agent_type == AGENT_LABELS[agent_type])
    total = await db.scalar(select(func.count()).select_from(ConversationSession).where(*conditions))
    turns = (
        select(func.count()).select_from(ConversationArchive)
        .where(ConversationArchive.session_id == ConversationSession.session_id, ConversationArchive.role == "user")
        .correlate(ConversationSession).scalar_subquery()
    )
    rows = (await db.execute(
        select(ConversationSession, turns.label("turn_count")).where(*conditions)
        .order_by(ConversationSession.last_message_time.desc(), ConversationSession.id.desc())
        .offset(page.offset).limit(page.page_size)
    )).all()
    items = [{
        "session_id": session.session_id, "agent_type": LABEL_TO_AGENT.get(session.agent_type, session.agent_type),
        "title": session.title, "customer_id": session.customer_id,
        "last_message_time": session.last_message_time.strftime("%Y-%m-%d %H:%M:%S"), "turn_count": count,
    } for session, count in rows]
    return ok(PageData[dict[str, Any]](items=items, total=int(total or 0), page=page.page, page_size=page.page_size))


@router.patch("/sessions/{session_id}", summary="重命名会话")
async def rename_session(
    session_id: str, body: SessionTitle,
    principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db),
):
    session = await _owned_session(session_id, principal, db)
    title = body.title.strip()
    if not 1 <= len(title) <= 50:
        raise BadRequestError("标题须为 1–50 字")
    session.title = title
    await db.commit()
    return ok({"session_id": session_id, "title": title})


@router.delete("/sessions/{session_id}", summary="删除会话")
async def delete_session(
    session_id: str, principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
):
    session = await _owned_session(session_id, principal, db)
    session.is_deleted = 1
    session.deleted_time = func.now()
    await db.commit()
    return ok({"session_id": session_id})


@router.get("/trace/{trace_id}", summary="调用链路（仅所有者）")
async def get_trace(
    trace_id: str, principal: Principal = Depends(get_principal), db: AsyncSession = Depends(get_db)
):
    if not re.fullmatch(SESSION_ID_PATTERN, trace_id):
        raise BadRequestError("trace_id 格式不正确")
    raw = await get_redis().get(f"trace:{trace_id}")
    if raw is None:
        raise NotFoundError("链路不存在或已过期")
    data = restore_identifiers(json.loads(raw))
    if int(data["user_id"]) != principal.user_id:
        raise ForbiddenError("链路不属于当前用户")
    await _owned_session(data["session_id"], principal, db)
    data.pop("user_id", None)
    data["session_id"] = mask_text(data["session_id"])
    return ok(data)


@router.get("/session/{session_id}/history", summary="会话历史（仅会话所有者）")
async def session_history(
    session_id: str,
    page: PageParams = Depends(),
    principal: Principal = Depends(get_principal),
    db: AsyncSession = Depends(get_db),
):
    await _owned_session(session_id, principal, db)
    total = await db.scalar(
        select(func.count()).select_from(ConversationArchive).where(ConversationArchive.session_id == session_id)
    )
    rows = (
        await db.scalars(
            select(ConversationArchive)
            .where(ConversationArchive.session_id == session_id)
            .order_by(ConversationArchive.turn_no, ConversationArchive.id)
            .offset(page.offset)
            .limit(page.page_size)
        )
    ).all()
    def _payload(row: ConversationArchive) -> dict[str, Any] | None:
        # 有 payload 时 tool_calls 列存的是 {"tool_calls": [...], "payload": {...}} 包
        if row.role != "assistant" or not isinstance(row.tool_calls, dict):
            return None
        stored = row.tool_calls.get("payload")
        return stored if isinstance(stored, dict) else None

    items = [
        HistoryItem(
            turn_no=row.turn_no,
            role=row.role,
            agent_type=LABEL_TO_AGENT.get(row.agent_type, row.agent_type),
            content=row.content,
            intent=row.intent,
            trace_id=row.trace_id if row.role == "assistant" else None,
            payload=_payload(row),
            create_time=row.create_time.replace(tzinfo=_TZ).isoformat(),
        )
        for row in rows
    ]
    return ok(PageData[HistoryItem](items=items, total=int(total or 0), page=page.page, page_size=page.page_size))
