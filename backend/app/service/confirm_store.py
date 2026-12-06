"""待二次确认记录（架构 4.4，表设计第八节，FR-504，OQ-29）。

Redis 键
- confirm:{token}        String（JSON），TTL 300 秒：完整业务参数、经办人 operator_id、会话 session_id、确认文案。
- session:{id}:meta      Hash 里的 pending_confirm_token 字段：该会话最新的待确认令牌（与 ai/memory/short_term.py
                         的 meta_key 是同一个键；本模块只读写这一个字段）。

两段 Lua 脚本，保证原子性：
- 发起（ISSUE）：写 confirm:{新令牌}；带会话时取出该会话上一个令牌并删除它的记录，再把新令牌记进会话元数据。
  所以同一会话里重新发起（例如改了金额）后，旧令牌不能再确认（"参数被改视为未确认"）。
  会话元数据键原本不存在时，给它设与令牌相同的 TTL，避免留下不过期的键。
- 确认（CONSUME）：读记录 → 比对 operator_id → 一致才删除并返回记录；会话元数据里的最新令牌是它时一并清掉。
  记录不存在（过期、已用过、已被同一会话的新操作替换）→ ConfirmExpired（400"确认已失效，请重新发起"）；
  确认人不是经办人 → ConfirmNotOwner（403），记录保留，原经办人仍可确认。

超时只靠 Redis TTL，不另存过期判断；expires_at 只用于展示。
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from redis.asyncio import Redis

from app.core.database import get_redis
from app.core.exceptions import BadRequestError, ForbiddenError

_TZ = ZoneInfo("Asia/Shanghai")

DEFAULT_TTL_SECONDS = 300
SESSION_TOKEN_FIELD = "pending_confirm_token"  # noqa: S105 - Hash 字段名，不是口令
EXPIRED_MESSAGE = "确认已失效，请重新发起"


def confirm_key(token: str) -> str:
    return f"confirm:{token}"


def session_meta_key(session_id: str) -> str:
    """与 app.ai.memory.short_term.meta_key 相同（测试里核对），这里不反向依赖 ai 层。"""
    return f"session:{session_id}:meta"


class ConfirmExpired(BadRequestError):
    default_message = EXPIRED_MESSAGE


class ConfirmNotOwner(ForbiddenError):
    default_message = "只有原经办人可以确认"


class ConfirmRecord(BaseModel):
    token: str
    op_type: str  # purchase / redeem / transfer
    params: dict[str, Any]  # 金额、份额是字符串
    operator_id: str  # 字符串，Lua 里直接比较，不经 Lua 数字转换
    session_id: str | None
    summary: str
    created_at: str
    expires_at: str


# KEYS[1]=confirm:{token}  KEYS[2]=session meta（可选）
# ARGV[1]=记录 JSON  ARGV[2]=TTL 秒  ARGV[3]=新令牌  ARGV[4]=会话字段名
_ISSUE_LUA = """
redis.call('SET', KEYS[1], ARGV[1], 'EX', tonumber(ARGV[2]))
if #KEYS >= 2 then
  local old = redis.call('HGET', KEYS[2], ARGV[4])
  if old and old ~= ARGV[3] then
    redis.call('DEL', 'confirm:' .. old)
  end
  local existed = redis.call('EXISTS', KEYS[2])
  redis.call('HSET', KEYS[2], ARGV[4], ARGV[3])
  if existed == 0 then
    redis.call('EXPIRE', KEYS[2], tonumber(ARGV[2]))
  end
end
return 1
"""

# KEYS[1]=confirm:{token}
# ARGV[1]=确认人 user_id（字符串）  ARGV[2]=令牌  ARGV[3]=会话字段名
# 返回 {0}=不存在  {1}=不是经办人（记录保留）  {2, 记录}=已删除
_CONSUME_LUA = """
local raw = redis.call('GET', KEYS[1])
if not raw then
  return {0}
end
local rec = cjson.decode(raw)
if tostring(rec['operator_id']) ~= ARGV[1] then
  return {1}
end
redis.call('DEL', KEYS[1])
local sid = rec['session_id']
if type(sid) == 'string' and sid ~= '' then
  local mk = 'session:' .. sid .. ':meta'
  if redis.call('HGET', mk, ARGV[3]) == ARGV[2] then
    redis.call('HDEL', mk, ARGV[3])
  end
end
return {2, raw}
"""


# 作废（用户说"取消"）：与 CONSUME 同样先比对经办人，一致才删除记录，并清掉会话元数据里指向它的字段
# KEYS[1]=confirm:{token}  ARGV[1]=操作人 user_id  ARGV[2]=令牌  ARGV[3]=会话字段名
# 返回 0=不存在  1=不是经办人（记录保留）  2=已删除
_REVOKE_LUA = """
local raw = redis.call('GET', KEYS[1])
if not raw then
  return 0
end
local rec = cjson.decode(raw)
if tostring(rec['operator_id']) ~= ARGV[1] then
  return 1
end
redis.call('DEL', KEYS[1])
local sid = rec['session_id']
if type(sid) == 'string' and sid ~= '' then
  local mk = 'session:' .. sid .. ':meta'
  if redis.call('HGET', mk, ARGV[3]) == ARGV[2] then
    redis.call('HDEL', mk, ARGV[3])
  end
end
return 2
"""


def new_token() -> str:
    """32 个 URL 安全字符（192 位随机数）。"""
    return secrets.token_urlsafe(24)


class ConfirmStore:
    def __init__(self, redis: Redis | None = None, *, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
        self._redis = redis
        self.ttl_seconds = ttl_seconds

    @property
    def redis(self) -> Redis:
        return self._redis if self._redis is not None else get_redis()

    async def issue(
        self,
        *,
        op_type: str,
        params: dict[str, Any],
        operator_id: int,
        session_id: str | None,
        summary: str,
    ) -> ConfirmRecord:
        now = datetime.now(_TZ)
        token = new_token()
        record = ConfirmRecord(
            token=token,
            op_type=op_type,
            params=params,
            operator_id=str(operator_id),
            session_id=session_id or None,
            summary=summary,
            created_at=now.isoformat(timespec="seconds"),
            expires_at=(now + timedelta(seconds=self.ttl_seconds)).isoformat(timespec="seconds"),
        )
        keys = [confirm_key(token)]
        if record.session_id:
            keys.append(session_meta_key(record.session_id))
        script = self.redis.register_script(_ISSUE_LUA)
        await script(
            keys=keys,
            args=[record.model_dump_json(), str(self.ttl_seconds), token, SESSION_TOKEN_FIELD],
        )
        return record

    async def consume(self, token: str, operator_id: int) -> ConfirmRecord:
        """原子地"比对经办人后删除"。失效抛 ConfirmExpired（400），换人抛 ConfirmNotOwner（403）。"""
        script = self.redis.register_script(_CONSUME_LUA)
        res = await script(keys=[confirm_key(token)], args=[str(operator_id), token, SESSION_TOKEN_FIELD])
        status = int(res[0])
        if status == 0:
            raise ConfirmExpired()
        if status == 1:
            raise ConfirmNotOwner()
        raw = res[1]
        if isinstance(raw, bytes):
            raw = raw.decode()
        return ConfirmRecord.model_validate(json.loads(raw))

    async def revoke(self, token: str, operator_id: int) -> bool:
        """作废待确认记录（2026-12-06 补：对话里说"取消"）。只有原经办人能作废；返回是否真的删掉了一条。"""
        script = self.redis.register_script(_REVOKE_LUA)
        res = await script(keys=[confirm_key(token)], args=[str(operator_id), token, SESSION_TOKEN_FIELD])
        return int(res) == 2

    async def latest_token(self, session_id: str) -> str | None:
        """会话里最新的待确认令牌（对话里说"确认"时，Agent 先校验会话归属，再用它调用确认）。"""
        return await self.redis.hget(session_meta_key(session_id), SESSION_TOKEN_FIELD)

    async def exists(self, token: str) -> bool:
        return bool(await self.redis.exists(confirm_key(token)))
