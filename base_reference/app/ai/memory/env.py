"""本地 Mem0 长期记忆可用性。"""

from __future__ import annotations


def memory_availability() -> tuple[bool, str | None]:
    from app.ai.memory.fact_store import get_fact_store

    store = get_fact_store()
    available, reason = store.availability()
    if available:
        return True, None
    return False, reason
