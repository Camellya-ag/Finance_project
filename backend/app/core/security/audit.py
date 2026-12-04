"""审计日志（NFR-13）：授权拒绝、授权变更都写 app.audit，落盘到 audit.log 和 info.log。

字段只记 ID、编码和原因，不记口令、令牌、证件号等敏感值；日志格式化器还会再脱敏一次。
"""

from __future__ import annotations

import json
import logging
from typing import Any

audit_logger = logging.getLogger("app.audit")


def audit(event: str, **fields: Any) -> None:
    payload = {"event": event, **fields}
    audit_logger.warning("AUDIT %s", json.dumps(payload, ensure_ascii=False, default=str, sort_keys=True))
