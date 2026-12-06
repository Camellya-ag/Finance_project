# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""三层记忆各演示 1 例（FR-701，需求验收原样三条）：

- 短期（Redis 会话上下文）：同一会话第 3 轮引用第 1 轮内容。
- 中期（MySQL 画像 + Redis 缓存）：第二次读画像命中 Redis。
- 长期（知识库 Milvus/MySQL）：回答引用知识库来源。

不写新功能，只用现有实现演示。
"""

from __future__ import annotations

import time
import uuid

import pytest
from sqlalchemy import select, update

from app.ai.memory.short_term import ShortTermMemory
from app.model.entities import FinCustomerProfile
from app.service.knowledge import KnowledgeService
from app.service.profile import get_profile_cached
from tests.memory.conftest import new_sid
from tests.rag.conftest import make_retriever
from tests.rag.fakes import HashEmbedder, MemoryStorage, MemoryVectorStore

pytestmark = pytest.mark.db


# ---------------------------------------------------------------------------
# 短期记忆：同一会话第 3 轮引用第 1 轮内容
# ---------------------------------------------------------------------------
async def test_short_term_third_turn_recalls_first_turn(memory_redis):
    """第 1 轮客户说"我偏好债券基金"，第 3 轮召回的对话里仍带着这句原文：
    Agent 在第 3 轮能引用第 1 轮内容，靠的是 Redis 里的会话上下文（短期记忆）。"""
    sid = new_sid()
    mem = ShortTermMemory()
    await memory_redis.hset(
        f"session:{sid}:meta", mapping={"owner": "1", "created_at": str(time.time()), "turn_no": "0"}
    )
    await mem.append(sid, "user", "我偏好债券基金", turn_no=1)
    await mem.append(sid, "assistant", "好的，已记下您的偏好。", turn_no=1)
    await mem.append(sid, "user", "稳健增利债券A怎么样？", turn_no=2)
    await mem.append(sid, "assistant", "它是中低风险债券基金。", turn_no=2)

    recalled = await mem.recall(sid)  # 第 3 轮提问前召回上下文
    user_turn_1 = [m for m in recalled if m.get("turn_no") == 1 and m.get("role") == "user"]
    assert user_turn_1 and "我偏好债券基金" in user_turn_1[0]["content"]
    assert any(m.get("turn_no") == 2 for m in recalled)


# ---------------------------------------------------------------------------
# 中期记忆：第二次读画像命中 Redis
# ---------------------------------------------------------------------------
async def test_mid_term_second_read_hits_redis_cache(db_session, world, memory_redis):
    """Cache-Aside（架构 4.7）：第一次读查库并回写 Redis，第二次读命中缓存续期——
    直接改库（绕过服务的删缓存）后，第二次读到的仍是缓存里的值，证明走了 Redis 而不是 MySQL。"""
    customer = world.users["cust1"]
    profile = (
        await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer.id))
    ).first()
    profile.risk_level_code = "C2"
    profile.risk_level = "稳健型"
    profile.occupation = "教师"
    await db_session.flush()
    await memory_redis.delete(f"profile:{customer.id}")  # world 其他用例可能留过缓存

    first = await get_profile_cached(db_session, customer.id, include_staff_fields=True)
    assert first["occupation"] == "教师"  # 第一次：查库并回写缓存
    assert await memory_redis.exists(f"profile:{customer.id}") == 1

    # 绕过服务直接改库：服务不知情，不会删缓存
    await db_session.execute(
        update(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer.id).values(occupation="医生")
    )
    second = await get_profile_cached(db_session, customer.id, include_staff_fields=True)
    assert second["occupation"] == "教师"  # 第二次命中 Redis 缓存（库里已是"医生"）
    in_db = (
        await db_session.scalars(select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer.id))
    ).first().occupation
    assert in_db == "医生"


# ---------------------------------------------------------------------------
# 长期记忆：回答引用知识库来源
# ---------------------------------------------------------------------------
KNOWLEDGE_TEXT = "## 稳健增利债券A\n稳健增利债券A的起投金额为1000元，申购后T+1日确认份额，风险等级R2。\n"


async def test_long_term_answer_cites_knowledge_source(db_session, memory_redis):
    """知识检索（长期记忆）：上传的产品说明入库后，检索命中切片并带出来源文件名——
    回答引用"稳健增利债券A产品说明.txt"这个知识库来源，而不是模型编造。"""
    embedder = HashEmbedder()
    store = MemoryVectorStore()
    storage = MemoryStorage()
    service = KnowledgeService(db_session, embedder=embedder, store=store, storage=storage, redis=memory_redis)
    res = await service.upload(
        filename="稳健增利债券A产品说明.txt",
        data=KNOWLEDGE_TEXT.encode(),
        knowledge_type="产品说明",
        uploaded_by=None,
        doc_key=f"t-{uuid.uuid4().hex[:10]}",
        title="稳健增利债券A产品说明",
        access_scope=None,
        create_if_missing=True,
    )
    assert res.chunk_count >= 1

    retriever = make_retriever(db_session, embedder, store)
    out = await retriever.retrieve("稳健增利债券A的起投金额是多少", collection="product", min_score=0.1)
    assert out.hits and not out.below_threshold
    top = out.hits[0]
    assert top.source == "稳健增利债券A产品说明.txt"  # 答案要引用的知识库来源
    assert "起投金额为1000元" in top.content  # 答案内容来自切片原文
