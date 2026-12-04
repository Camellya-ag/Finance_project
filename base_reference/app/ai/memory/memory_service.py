"""记忆设置、会话登记与 memories 查询。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid
from datetime import datetime, timezone, timedelta

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.short_term.persistence.config import resolve_chat_storage
from app.core.exceptions.errors import BusinessError
from app.core.database import get_db
from app.ai.agents.chat_agent.schemas import MemorySettingsData, MemorySettingsPutRequest
from app.ai.memory.short_term.chat_session_service import ChatSessionService
from app.ai.memory.context_assembler import MemoryContextAssembler, _enumerate_turns, prefix_hash, validate_input_messages
from app.ai.memory.budget import estimate_prompt_tokens
from app.ai.memory.short_term.memory_repository import MemoryRepository
from app.ai.memory.defaults import DEFAULT_MEMORY_SETTINGS, memory_context_mode_options, normalize_memory_settings
from app.ai.memory.env import memory_availability
from app.ai.memory.fact_store import get_fact_store
from app.ai.memory.safety import MemoryFactNotFoundError, MemoryUnavailableError, UnsafeMemoryInputError
from app.ai.memory.summary import summarize_turns
from app.ai.tools.registry import DEEPSEEK_TOOLS

beijing = timezone(timedelta(hours=8))
_session_locks: dict[tuple[int, str], asyncio.Lock] = {}


class MemoryService:
    def __init__(self, db: AsyncSession, *, adapter=None, summarize=None):
        self.db = db
        self.adapter = adapter or get_fact_store()
        self.summarize = summarize or summarize_turns
        self._settings_snapshot = None

    async def _status(self, user_id, session_id, kind):
        row = await MemoryRepository.latest_task(self.db, user_id, session_id, kind)
        return {"state": row.state if row else "idle", "message": row.message if row else None,
                "retryable": bool(row and row.state == "failed" and kind == "cleanup"),
                "updated_at": row.updated_at.isoformat() if row and row.updated_at else None}

    async def _start_task(self, user_id, session_id, kind, request_id):
        task_id = hashlib.sha256(f"{user_id}:{session_id}:{kind}:{request_id}".encode()).hexdigest()
        existing = await MemoryRepository.get_task(self.db, task_id)
        if existing:
            return None
        row = MemoryRepository.create_task(self.db, task_id, user_id, session_id, kind)
        await self.db.commit()
        return row

    async def _finish_task(self, task, state, message=None):
        task.state, task.message = state, message
        task.updated_at = datetime.now(beijing)
        await self.db.commit()

    async def _update_summary(self, user_id, session_id, messages, settings, model, request_id, *, expected_version=None, check_version=False):
        task = await self._start_task(user_id, session_id, "summary", request_id)
        if not task:
            return
        task_id = task.id
        try:
            async with _session_locks.setdefault((user_id, session_id), asyncio.Lock()):
                await self.assert_session_active(user_id, session_id)
                dialog = [m for m in messages if m.role != "system"]
                turns = _enumerate_turns(dialog)
                # The current unanswered turn counts towards the recent window.
                pending = bool(turns and len(turns[-1]) == 1)
                target = min(len(turns) - int(pending), max(0, len(turns) - int(settings['window_turns'])))
                row = await MemoryRepository.get_chat_memory_session(self.db, user_id, session_id)
                if check_version and (row.version if row else None) != expected_version:
                    await self._finish_task(task, "success", "较新的摘要已保存，本次跳过旧更新")
                    return
                if target <= 0:
                    if row and row.summary_text:
                        row.summary_text, row.prefix_hash, row.covered_turns = "", None, 0
                        row.version = (row.version or 0) + 1
                        row.summary_status = "idle"
                    await self._finish_task(task, "success")
                    return
                valid = bool(row and row.summary_text and 0 < row.covered_turns <= target
                             and row.prefix_hash == prefix_hash(dialog, row.covered_turns))
                covered = row.covered_turns if valid else 0
                if valid and covered == target:
                    await self._finish_task(task, "success")
                    return
                summary = await self.summarize(row.summary_text if valid else "", turns[covered:target],
                                               int(settings['summary_max_chars']), model)
                await self.assert_session_active(user_id, session_id)
                if not row:
                    row = MemoryRepository.create_chat_memory_session(self.db, user_id, session_id)
                row.summary_text = summary
                row.covered_turns = target
                row.prefix_hash = prefix_hash(dialog, target)
                row.version = (row.version or 0) + 1
                row.summary_status = 'success'
                row.summary_updated_at = datetime.now(beijing)
                await self._finish_task(task, 'success')
        except Exception:
            await self.db.rollback()
            task = await MemoryRepository.get_task(self.db, task_id)
            if task:
                await self._finish_task(task, 'failed', '摘要更新失败，本次保留未摘要原文')

    async def get_settings(self, user_id: int) -> MemorySettingsData:
        data, version = await MemoryRepository.get_settings(self.db, user_id)
        return MemorySettingsData(**data, settings_version=version)

    async def put_settings(self, user_id: int, body: MemorySettingsPutRequest) -> MemorySettingsData:
        raw = body.model_dump()
        try:
            normalized = normalize_memory_settings(raw)
            normalized, version = await MemoryRepository.upsert_settings(self.db, user_id, normalized)
        except ValueError as exc:
            raise BusinessError(str(exc), status_code=422) from exc
        await self.db.commit()
        return MemorySettingsData(**normalized, settings_version=version)

    async def _ensure_registry(self, user_id: int, session_id: str):
        row = await MemoryRepository.get_registry_by_id(self.db, session_id)
        if row is not None:
            if row.user_id != user_id:
                raise BusinessError("会话 ID 已被其他用户登记", status_code=409)
            if row.status == "deleted":
                raise BusinessError("会话记忆已删除，请新建会话", status_code=409)
            return row
        return await MemoryRepository.create_session_registry(self.db, user_id, session_id)

    async def ensure_session_registered(self, user_id: int, session_id: str) -> None:
        await self._ensure_registry(user_id, session_id)
        await self.db.commit()

    async def assert_session_active(self, user_id: int, session_id: str) -> None:
        row = await MemoryRepository.get_session_registry(self.db, user_id, session_id)
        if row is None:
            raise BusinessError("会话未登记记忆，请先打开该会话", status_code=422)
        if row.status == "deleted":
            raise BusinessError("会话记忆已删除", status_code=404)

    async def assemble_chat_messages(
        self,
        *,
        user_id: int,
        session_id: str | None,
        messages: list,
        external_system_prompt: str | None,
        model: str = "deepseek-chat",
        output_tokens: int | None = None,
    ) -> tuple[list, dict]:
        from app.ai.agents.chat_agent.schemas import DeepSeekChatMessage

        settings_data, settings_version = await MemoryRepository.get_settings(self.db, user_id)
        if session_id:
            # Also validates the backing session in server-side storage modes.
            # This makes an early send safe while the panel is still registering.
            await self.register_session(user_id, session_id)

        if settings_data.get("context_mode") == "summary_recent":
            if not session_id:
                raise BusinessError("摘要策略需要 session_id", status_code=422)
        if settings_data.get("long_term_enabled") and settings_data.get("long_term_scope") == "session" and not session_id:
            raise BusinessError("会话级长期记忆需要 session_id", status_code=422)

        merged = list(messages)
        has_system = merged and merged[0].role == "system"
        ext = (external_system_prompt or "").strip()
        if ext:
            if has_system:
                raise BusinessError("system_prompt 与 messages 首条 system 不能同时提供", status_code=422)
            merged = [DeepSeekChatMessage(role="system", content=ext), *merged]

        validate_input_messages(merged)
        self._settings_snapshot = dict(settings_data)
        warnings = []
        facts = []
        if settings_data.get("long_term_enabled"):
            try:
                facts = await self.adapter.search(user_id, session_id, merged[-1].content)
            except (MemoryUnavailableError, UnsafeMemoryInputError) as exc:
                warnings.append(str(exc))
            except Exception:
                warnings.append("长期记忆检索失败，本次未注入事实")

        summary_text: str | None = None
        summary_eligible = False
        if session_id and settings_data.get("context_mode") == "summary_recent":
            dialog = [item for item in merged if item.role != "system"]
            turns = _enumerate_turns(dialog)
            target = max(0, len(turns) - int(settings_data["window_turns"]))
            row = await MemoryRepository.get_chat_memory_session(self.db, user_id, session_id)
            if target and (not row or not row.summary_text or row.covered_turns != target
                           or row.prefix_hash != prefix_hash(dialog, row.covered_turns)):
                await self._update_summary(user_id, session_id, merged, settings_data, model, uuid.uuid4().hex)
                row = await MemoryRepository.get_chat_memory_session(self.db, user_id, session_id)
            if row and row.summary_text:
                summary_text = row.summary_text
                summary_eligible = row.summary_status == "success" and row.covered_turns > 0

        assembled = MemoryContextAssembler().assemble(
            messages=merged,
            settings=settings_data,
            summary_text=summary_text,
            summary_injection_eligible=summary_eligible,
            summary_covered_turns=row.covered_turns if session_id and settings_data.get("context_mode") == "summary_recent" and row else 0,
            summary_prefix_hash=row.prefix_hash if session_id and settings_data.get("context_mode") == "summary_recent" and row else None,
            facts=facts, model=model, output_tokens=output_tokens,
            tool_tokens=estimate_prompt_tokens([], DEEPSEEK_TOOLS),
        )
        metadata = {
            "session_id": session_id,
            "settings_version": settings_version,
            "context_message_count": assembled.context_message_count,
            "estimated_context_tokens": assembled.estimated_context_tokens,
            "memory_warnings": warnings + assembled.memory_warnings,
            "summary_version": row.version if session_id and settings_data.get("context_mode") == "summary_recent" and row else None,
            "fact_ids": assembled.injected_fact_ids,
        }
        return assembled.messages, metadata

    async def complete_chat(self, *, user_id, session_id, messages, reply, metadata, request_id, model="deepseek-chat"):
        """Only successful answers are eligible for memory updates."""
        from app.ai.agents.chat_agent.schemas import DeepSeekChatMessage
        settings = self._settings_snapshot or (await MemoryRepository.get_settings(self.db, user_id))[0]
        if not session_id:
            return
        try:
            await self.assert_session_active(user_id, session_id)
            if settings.get("context_mode") == "summary_recent":
                completed = [*messages, DeepSeekChatMessage(role="assistant", content=reply)]
                await self._update_summary(user_id, session_id, completed, settings, model, request_id,
                    expected_version=metadata.get("summary_version"), check_version=True)
                status = await self._status(user_id, session_id, "summary")
                if status["state"] == "failed":
                    metadata.setdefault("memory_warnings", []).append(status["message"])
            if settings.get("long_term_enabled"):
                async with _session_locks.setdefault((user_id, session_id), asyncio.Lock()):
                    await self.assert_session_active(user_id, session_id)
                    task = await self._start_task(user_id, session_id, "facts", request_id)
                    if not task:
                        return
                    try:
                        await self.adapter.add(
                            user_id,
                            session_id,
                            [
                                {"role": "user", "content": messages[-1].content},
                                {"role": "assistant", "content": reply},
                            ],
                            settings["long_term_scope"],
                            model=model,
                        )
                        await self._finish_task(task, "success")
                    except Exception as exc:
                        await self._finish_task(task, "failed", str(exc) if isinstance(exc, (MemoryUnavailableError, UnsafeMemoryInputError)) else "长期记忆保存失败")
                        metadata.setdefault("memory_warnings", []).append(task.message)
        except Exception:
            await self.db.rollback()
            metadata.setdefault("memory_warnings", []).append("本轮记忆更新失败，请稍后重试")

    def context_hint(self, settings: dict, *, memory_ready: bool | None = None) -> str:
        mode = settings.get("context_mode", "full")
        labels = {
            "full": "全量上下文",
            "sliding_window": f"滑动窗口 {settings.get('window_turns', 10)} 轮",
            "token_budget": f"Token 预算 {settings.get('max_context_tokens', 8000)}",
            "summary_recent": f"摘要 + 最近 {settings.get('window_turns', 10)} 轮",
        }
        hint = labels.get(mode, mode)
        if settings.get("long_term_enabled"):
            if memory_ready is False:
                hint += " · 长期记忆已开启但未就绪"
            else:
                hint += " · 长期记忆已开启"
        else:
            hint += " · 长期记忆未开启"
        return hint

    async def get_memories_page(
        self,
        user_id: int,
        session_id: str,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict:
        await self.assert_session_active(user_id, session_id)
        settings_data, _ = await MemoryRepository.get_settings(self.db, user_id)
        available = await self.adapter.initialize()
        _, reason = self.adapter.availability()

        session_summary = None
        row = await MemoryRepository.get_chat_memory_session(self.db, user_id, session_id)
        if row and row.summary_text:
            updated = row.summary_updated_at
            session_summary = {
                "text": row.summary_text,
                "updated_at": updated.isoformat() if updated else None,
                "injection_eligible": settings_data.get("context_mode") == "summary_recent"
                and row.summary_status == "success",
            }

        mem_status = "available" if available else "unavailable"
        facts = []
        if available:
            try:
                facts = await self.adapter.list_facts(user_id, session_id)
            except Exception:
                mem_status, reason = "degraded", "长期记忆暂时无法读取，请稍后重试"
        facts.sort(key=lambda f: (f.get("scope") != "user", str(f.get("updated_at") or ""), str(f.get("id") or "")))
        signature = hashlib.sha256(json.dumps(facts, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        offset = 0
        if cursor:
            try:
                payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
                if payload["user"] != user_id or payload["session"] != session_id or payload["signature"] != signature:
                    raise ValueError
                offset = int(payload["offset"])
                if offset < 0 or offset > len(facts): raise ValueError
            except (ValueError, KeyError, TypeError, UnicodeError):
                raise BusinessError("记忆列表已变化，请重新加载", status_code=409) from None
        page = facts[offset:offset + limit]
        for fact in page:
            fact["search_eligible"] = bool(settings_data.get("long_term_enabled") and mem_status == "available")
        next_cursor = None
        if offset + limit < len(facts):
            next_cursor = base64.urlsafe_b64encode(json.dumps({"user": user_id, "session": session_id,
                "signature": signature, "offset": offset + limit}).encode()).decode()
        return {
            "context_hint": self.context_hint(
                settings_data,
                memory_ready=available if settings_data.get("long_term_enabled") else None,
            ),
            "session_summary": session_summary,
            "facts": page,
            "next_cursor": next_cursor,
            "memory_status": mem_status,
            "memory_unavailable_reason": reason,
            "update_status": {
                "summary": await self._status(user_id, session_id, "summary"),
                "facts": await self._status(user_id, session_id, "facts"),
                "cleanup": await self._status(user_id, session_id, "cleanup"),
            },
        }

    async def register_session(self, user_id: int, session_id: str) -> dict:
        try:
            if str(uuid.UUID(session_id)) != session_id: raise ValueError
        except (ValueError, AttributeError):
            raise BusinessError("无效的会话 ID", status_code=422) from None
        storage = resolve_chat_storage()
        if storage != "localstorage":
            chat_svc = ChatSessionService(self.db)
            try:
                await chat_svc.get_session(user_id, session_id)
            except BusinessError:
                raise
        row = await self._ensure_registry(user_id, session_id)
        await self.db.commit()
        return {"session_id": row.id, "status": row.status}

    async def get_registry(self, user_id: int, session_id: str) -> dict:
        row = await MemoryRepository.get_session_registry(self.db, user_id, session_id)
        if row is None:
            raise BusinessError("会话未登记", status_code=404)
        return {"session_id": row.id, "status": row.status, "cleanup_status": row.cleanup_status}

    async def delete_session_memory(self, user_id: int, session_id: str) -> dict:
        row = await MemoryRepository.get_session_registry(self.db, user_id, session_id)
        if row is None:
            return {"session_id": session_id, "cleanup_status": "success"}
        async with _session_locks.setdefault((user_id, session_id), asyncio.Lock()):
            row.status = "deleted"
            row.cleanup_status = "pending"
            mem = await MemoryRepository.get_chat_memory_session(self.db, user_id, session_id)
            if mem is not None:
                await MemoryRepository.delete_chat_memory_session(self.db, mem)
            await self.db.commit()
            try:
                if not await self.adapter.initialize():
                    raise MemoryUnavailableError("长期记忆不可用")
                await self.adapter.cleanup_session(user_id, session_id)
                row.cleanup_status = "success"
            except Exception:
                row.cleanup_status = "failed"
            await self.db.commit()
            return {"session_id": session_id, "status": "deleted", "cleanup_status": row.cleanup_status}

    async def delete_fact(self, user_id, session_id, memory_id):
        await self.assert_session_active(user_id, session_id)
        try:
            await self.adapter.delete_fact(user_id, session_id, memory_id)
        except MemoryFactNotFoundError:
            raise BusinessError("记忆事实不存在", status_code=404) from None
        except MemoryUnavailableError:
            raise BusinessError("长期记忆不可用，请稍后重试", status_code=503) from None

    @staticmethod
    def default_settings_payload() -> dict:
        return dict(DEFAULT_MEMORY_SETTINGS)

    @staticmethod
    def config_extensions() -> dict:
        available, reason = memory_availability()
        return {
            "memory_available": available,
            "memory_unavailable_reason": reason,
            "memory_context_modes": memory_context_mode_options(),
            "memory_default_settings": dict(DEFAULT_MEMORY_SETTINGS),
        }


def memory_service(db: AsyncSession = Depends(get_db)) -> MemoryService:
    return MemoryService(db)

