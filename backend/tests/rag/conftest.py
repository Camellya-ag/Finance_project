"""RAG 测试夹具。

- Embedder 一律用确定性的假实现，不调百炼。
- 向量库有两种：内存版（总是跑）和真实 Milvus 上带测试前缀的 3 个临时集合（连不上就跳过）。
  临时集合名形如 t_d2_<随机>_fin_faq_collection，会话结束时 drop；永远不碰正式的 3 个集合。
- 对象存储用内存版，不往真实 MinIO 桶里写。
- 数据库写入走 tests/conftest.py 的 db_session（外层事务回滚）。检索时复核状态也用同一个会话。
- Redis 用 15 号库，测试结束删掉本次写过的 knowledge:version:t-* 键。
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from app.ai.rag.contract import set_retriever
from app.ai.rag.retrieval import MilvusVectorStore, RagRetriever
from app.core.config import get_settings
from app.core.database import get_db, get_redis
from app.main import create_app
from app.service.knowledge import KnowledgeService
from tests.rag.fakes import HashEmbedder, MemoryStorage, MemoryVectorStore


async def _drop_quietly(store: MilvusVectorStore) -> None:
    try:
        await store.drop_collections()
    except Exception:  # noqa: BLE001, S110
        pass


@pytest.fixture(scope="session")
async def milvus_store():
    """真实 Milvus 上的临时集合。连不上时给 None，依赖它的参数化用例会跳过。"""
    store = MilvusVectorStore(name_prefix=f"t_d2_{uuid.uuid4().hex[:8]}_")
    try:
        await store.ensure_collections()
    except Exception:  # noqa: BLE001
        yield None
        return
    yield store
    await _drop_quietly(store)


class TrackedStore:
    """包一层，记下插入过的 (集合, source_id)，用例结束后从真实 Milvus 清掉，避免用例之间互相占位。"""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.inserted: set[tuple[str, int]] = set()

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def insert(self, collection, rows):
        for r in rows:
            self.inserted.add((collection, r.source_id))
        return await self._inner.insert(collection, rows)

    async def cleanup(self) -> None:
        for collection, sid in self.inserted:
            try:
                await self._inner.delete_by_source(collection, sid)
            except Exception:  # noqa: BLE001, S110
                pass


@pytest.fixture(params=["memory", "milvus"])
async def store(request, milvus_store):
    if request.param == "memory":
        yield MemoryVectorStore()
        return
    if milvus_store is None:
        pytest.skip("Milvus 不可用")
    tracked = TrackedStore(milvus_store)
    yield tracked
    await tracked.cleanup()


@pytest.fixture
def mem_store():
    return MemoryVectorStore()


@pytest.fixture
def embedder():
    return HashEmbedder()


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
async def redis_knowledge():
    r = get_redis()

    async def _clear():
        keys = [k async for k in r.scan_iter(match="knowledge:version:t-*")]
        if keys:
            await r.delete(*keys)

    await _clear()
    yield r
    await _clear()


def make_retriever(db_session, embedder, store, **overrides):
    @asynccontextmanager
    async def session_factory():
        yield db_session

    settings = get_settings().model_copy(update=overrides) if overrides else get_settings()
    return RagRetriever(embedder, store, session_factory, settings)


def make_service(db_session, embedder, store, storage, redis):
    return KnowledgeService(db_session, embedder=embedder, store=store, storage=storage, redis=redis)


@pytest.fixture
def retriever(db_session, embedder, store):
    return make_retriever(db_session, embedder, store)


@pytest.fixture
def service(db_session, embedder, store, storage, redis_knowledge):
    return make_service(db_session, embedder, store, storage, redis_knowledge)


@pytest.fixture
async def rag_client(db_session, embedder, mem_store, storage, redis_knowledge):
    """HTTP 客户端：数据库、知识服务、检索实现都换成测试用的。"""
    from httpx import ASGITransport, AsyncClient

    from app.api.knowledge import get_knowledge_service

    app = create_app()

    async def _db():
        yield db_session

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_knowledge_service] = lambda: make_service(
        db_session, embedder, mem_store, storage, redis_knowledge
    )
    set_retriever(make_retriever(db_session, embedder, mem_store))
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    set_retriever(None)



@pytest.fixture
async def db_session(db_session):
    """覆盖上层的 db_session：在本测试的事务里先把库里已导入的真实知识文档藏起来，测试结束随事务回滚恢复。

    真实知识库导入后，fin_knowledge_meta 里有与导入脚本同名的 doc_key 和"有效"状态的正文，
    会让"幂等导入""关键词降级"这类按全表断言的用例误判。
    """
    await db_session.execute(
        text(
            "UPDATE fin_knowledge_meta SET doc_key = CONCAT('zz-real-', id), status = '过期' "
            "WHERE doc_key NOT LIKE 'zz-real-%'"
        )
    )
    yield db_session
