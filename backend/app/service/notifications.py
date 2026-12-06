"""员工通知：按用户保存最近 100 条，保存七天。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.database import get_redis

_TZ = ZoneInfo("Asia/Shanghai")
NOTIFICATION_TTL = 7 * 86400

# 通知和完成标记原子写入，失败时不会留下部分接收人已处理的状态。
_NOTIFY_LUA = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
for i = 2, #KEYS do
  local kind = redis.call('TYPE', KEYS[i]).ok
  if kind ~= 'none' and kind ~= 'list' then
    return redis.error_reply('通知键类型错误')
  end
end
for i = 2, #KEYS do
  redis.call('LPUSH', KEYS[i], ARGV[1])
  redis.call('LTRIM', KEYS[i], 0, 99)
  redis.call('EXPIRE', KEYS[i], 604800)
end
redis.call('SET', KEYS[1], '1', 'EX', 691200, 'NX')
return 1
"""


async def write_notifications(dedup_key: str, user_ids: set[int], item: dict[str, Any]) -> bool:
    keys = [dedup_key, *(f"notify:{user_id}" for user_id in sorted(user_ids))]
    return bool(await get_redis().eval(_NOTIFY_LUA, len(keys), *keys, json.dumps(item, ensure_ascii=False)))


async def list_notifications(user_id: int, since: datetime | None = None) -> list[dict[str, Any]]:
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=_TZ)
    result = []
    for raw in await get_redis().lrange(f"notify:{user_id}", 0, 99):
        item = json.loads(raw)
        created = datetime.fromisoformat(item["create_time"])
        if created.tzinfo is None:
            created = created.replace(tzinfo=_TZ)
        if since is None or created > since:
            result.append(item)
    return result
