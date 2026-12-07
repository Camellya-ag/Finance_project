"""短期记忆（Redis）与会话归档（MySQL），架构 4.7、表设计 3.9 与第八节，FR-106、FR-702、FR-808。

Redis
- session:{id}:messages  List，rpush 追加，元素是 JSON {role, content, turn_no, intent}。
- session:{id}:meta      Hash：owner（用户 id）、created_at（秒）、turn_no（已分配到的最大轮次号）。
- 每次访问把两个键的 TTL 设为 min(空闲 30 分钟, 距创建满 24 小时的剩余时间)；剩余不足 1 秒就删键。
- 召回：4096 token 预算（tiktoken cl100k_base），从最新的轮次往前累加，超出就丢最早的轮次。
  所以第 21 轮、第 100 轮照常可用，只是更早的轮次不再进提示词。

MySQL
- conversation_archive：用户消息到达时写 user 行，回复完成再写 assistant 行（由 AgentBase 的 try/finally 保证）。
  (session_id, turn_no, role) 唯一，重复写入被唯一键挡住并忽略。内容与 tool_calls 写入前先脱敏（NFR-08）。
- 会话归属以库里第一行的 user_id 为准：Redis 的 meta 过期后，仍能判断会话是谁的。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_redis
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.mask import mask_text
from app.model.entities import ConversationArchive, ConversationSession

logger = logging.getLogger("app.memory")

MAX_STORED_MESSAGES = 200  # 单个会话在 Redis 里最多留 200 条，防止 24 小时内无限增长
_MSG_OVERHEAD_TOKENS = 4


def messages_key(session_id: str) -> str:
    return f"session:{session_id}:messages"


def meta_key(session_id: str) -> str:
    return f"session:{session_id}:meta"


@lru_cache(maxsize=1)
def _encoding():
    import tiktoken

    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    return len(_encoding().encode(text, disallowed_special=())) + _MSG_OVERHEAD_TOKENS


def compute_ttl(created_at: float, now: float, idle_seconds: int, max_age_seconds: int) -> int:
    """TTL = min(空闲 TTL, 距创建满 max_age 的剩余时间)。返回 <= 0 表示会话已满 24 小时。"""
    remaining = int(created_at + max_age_seconds - now)
    return min(idle_seconds, remaining)


def trim_to_budget(messages: list[dict[str, Any]], budget: int) -> list[dict[str, Any]]:
    """按轮次从最新往前累加 token，超过预算就停，返回按时间正序的消息。

    一轮（同一个 turn_no 的消息）要么整轮保留，要么整轮丢弃，避免只剩半轮。
    """
    turns: list[list[dict[str, Any]]] = []
    for m in messages:
        if turns and turns[-1][0].get("turn_no") == m.get("turn_no"):
            turns[-1].append(m)
        else:
            turns.append([m])
    kept: list[list[dict[str, Any]]] = []
    used = 0
    for turn in reversed(turns):
        cost = sum(count_tokens(str(m.get("content", ""))) for m in turn)
        if used + cost > budget:
            break
        kept.append(turn)
        used += cost
    return [m for turn in reversed(kept) for m in turn]


@dataclass(frozen=True)
class SessionMeta:
    owner: int
    created_at: float
    turn_no: int


class ShortTermMemory:
    def __init__(
        self,
        redis: Redis | None = None,
        *,
        token_budget: int | None = None,
        idle_ttl: int | None = None,
        max_age: int | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        s = get_settings()
        self._redis = redis
        self.token_budget = token_budget if token_budget is not None else s.SESSION_TOKEN_BUDGET
        self.idle_ttl = idle_ttl if idle_ttl is not None else s.SESSION_IDLE_TTL_SECONDS
        self.max_age = max_age if max_age is not None else s.SESSION_MAX_AGE_SECONDS
        self._clock = clock

    @property
    def redis(self) -> Redis:
        return self._redis if self._redis is not None else get_redis()

    # -- 归属与轮次 ------------------------------------------------------------
    async def ensure_session(self, session_id: str, user_id: int, db: AsyncSession) -> SessionMeta:
        """第一次出现的会话归属于当前用户；已归属他人则抛 ForbiddenError（403）。"""
        r = self.redis
        key = meta_key(session_id)
        owner = await r.hget(key, "owner")
        if owner is None:
            archived_owner = await db.scalar(
                select(ConversationArchive.user_id)
                .where(ConversationArchive.session_id == session_id)
                .order_by(ConversationArchive.id)
                .limit(1)
            )
            if archived_owner is not None and int(archived_owner) != user_id:
                raise ForbiddenError("会话不属于当前用户")
            base_turn = 0
            if archived_owner is not None:
                base_turn = int(
                    await db.scalar(
                        select(func.max(ConversationArchive.turn_no)).where(
                            ConversationArchive.session_id == session_id
                        )
                    )
                    or 0
                )
            # 以 HSETNX owner 为准：并发的第一次请求只有一个能绑定
            if await r.hsetnx(key, "owner", str(user_id)):
                await r.hsetnx(key, "created_at", f"{self._clock():.3f}")
                await r.hsetnx(key, "turn_no", str(base_turn))
            owner = await r.hget(key, "owner")
        if owner is None or int(owner) != user_id:
            raise ForbiddenError("会话不属于当前用户")
        await self.touch(session_id)
        return await self.get_meta(session_id)

    async def get_meta(self, session_id: str) -> SessionMeta:
        data = await self.redis.hgetall(meta_key(session_id))
        return SessionMeta(
            owner=int(data.get("owner", 0)),
            created_at=float(data.get("created_at", self._clock())),
            turn_no=int(data.get("turn_no", 0)),
        )

    async def next_turn(self, session_id: str) -> int:
        """原子分配下一个轮次号（并发请求拿到不同的号）。"""
        return int(await self.redis.hincrby(meta_key(session_id), "turn_no", 1))

    # -- TTL ------------------------------------------------------------------
    async def touch(self, session_id: str) -> int:
        """每次访问续期。返回设置的 TTL 秒数；会话已满 24 小时则删键并返回 0。"""
        r = self.redis
        created = await r.hget(meta_key(session_id), "created_at")
        created_at = float(created) if created is not None else self._clock()
        ttl = compute_ttl(created_at, self._clock(), self.idle_ttl, self.max_age)
        if ttl <= 0:
            await r.delete(meta_key(session_id), messages_key(session_id))
            return 0
        pipe = r.pipeline()
        pipe.expire(meta_key(session_id), ttl)
        pipe.expire(messages_key(session_id), ttl)
        await pipe.execute()
        return ttl

    # -- 消息 -----------------------------------------------------------------
    async def append(
        self, session_id: str, role: str, content: str, *, turn_no: int, intent: str | None = None
    ) -> None:
        r = self.redis
        item = json.dumps(
            {"role": role, "content": content, "turn_no": turn_no, "intent": intent}, ensure_ascii=False
        )
        pipe = r.pipeline()
        pipe.rpush(messages_key(session_id), item)
        pipe.ltrim(messages_key(session_id), -MAX_STORED_MESSAGES, -1)
        await pipe.execute()
        await self.touch(session_id)

    async def recall(self, session_id: str) -> list[dict[str, Any]]:
        """最近的对话（时间正序），总 token 不超过预算。同时续期。"""
        raw = await self.redis.lrange(messages_key(session_id), 0, -1)
        await self.touch(session_id)
        messages = [json.loads(x) for x in raw]
        return trim_to_budget(messages, self.token_budget)


_memory: ShortTermMemory | None = None


def get_short_term_memory() -> ShortTermMemory:
    global _memory
    if _memory is None:
        _memory = ShortTermMemory()
    return _memory


def set_short_term_memory(memory: ShortTermMemory | None) -> None:
    global _memory
    _memory = memory


# ---------------------------------------------------------------------------
# 归档
# ---------------------------------------------------------------------------
def _mask_json(value: Any) -> Any:
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, list):
        return [_mask_json(v) for v in value]
    if isinstance(value, dict):
        return {k: _mask_json(v) for k, v in value.items()}
    return value


async def write_archive_row(
    db: AsyncSession,
    *,
    session_id: str,
    turn_no: int,
    role: str,
    user_id: int,
    agent_type: str,
    content: str,
    customer_id: int | None = None,
    intent: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    payload: dict[str, Any] | None = None,
    trace_id: str | None = None,
) -> bool:
    """写一行归档（内容与 tool_calls 先脱敏）并提交。重复的 (session, turn, role) 被忽略。

    payload 是助手消息 final 事件的结构化数据（表格、图表、推荐等），与 tool_calls 同存 JSON 列，
    供历史接口回传、前端刷新后还原渲染。token 类字段在调用方归档前已剔除。
    失败只记日志、不向外抛：归档故障不能让已经生成的回复丢掉。返回是否写入成功。
    """
    stored_calls = tool_calls
    if payload:
        stored_calls = {"tool_calls": list(tool_calls or []), "payload": dict(payload)}
    row = ConversationArchive(
        session_id=session_id,
        turn_no=turn_no,
        role=role,
        user_id=user_id,
        agent_type=agent_type,
        customer_id=customer_id,
        intent=intent,
        content=mask_text(content) or "",
        tool_calls=_mask_json(stored_calls) if stored_calls else None,
        trace_id=trace_id,
    )
    try:
        async with db.begin_nested():
            if role == "user":
                stmt = mysql_insert(ConversationSession).values(
                    session_id=session_id, user_id=user_id, agent_type=agent_type,
                    customer_id=customer_id, title=(mask_text(content) or "")[:30],
                    last_message_time=func.now(),
                )
                stmt = stmt.on_duplicate_key_update(id=ConversationSession.id)
                await db.execute(stmt)
                session = await db.scalar(
                    select(ConversationSession).where(ConversationSession.session_id == session_id)
                    .with_for_update().execution_options(populate_existing=True)
                )
                if session.is_deleted:
                    raise NotFoundError("会话已删除")
                if session.user_id != user_id:
                    raise ForbiddenError("会话不属于当前用户")
            await db.execute(
                update(ConversationSession)
                .where(ConversationSession.session_id == session_id, ConversationSession.user_id == user_id,
                       ConversationSession.is_deleted == 0)
                .values(last_message_time=func.now())
            )
            db.add(row)
            await db.flush()
        await db.commit()
        return True
    except (ForbiddenError, NotFoundError):
        raise
    except IntegrityError:
        # begin_nested 已回滚保存点，外层事务里的其他待提交内容不受影响
        logger.info("归档行已存在，忽略: session=%s turn=%s role=%s", session_id, turn_no, role)
    except Exception as exc:  # noqa: BLE001
        logger.error("归档写入失败: session=%s turn=%s role=%s %s", session_id, turn_no, role, type(exc).__name__)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            logger.error("归档失败后回滚也失败")
    return False
