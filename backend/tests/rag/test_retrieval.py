"""Retriever 与知识服务：阈值、访问范围、版本切换、删除副作用、降级（FR-102、103、105、108）。

带 store 参数的用例在内存向量库和真实 Milvus（临时集合）上各跑一遍。
"""

from __future__ import annotations

import time
import uuid

import pytest
from sqlalchemy import select

from app.ai.rag.contract import ALL_SCOPES, PUBLIC_ONLY
from app.ai.rag.retrieval import MilvusVectorStore
from app.ai.rag.retrieval.config import SPECS
from app.ai.rag.retrieval.vector_store import VectorRow
from app.core.config import get_settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.model.entities import FinKnowledgeMeta
from app.service.knowledge import UnchangedContentError
from tests.rag.conftest import make_retriever
from tests.rag.fakes import hash_vector

pytestmark = pytest.mark.db

FAQ_TEXT = (
    "基金申购后多久确认?\t交易日15:00前提交的申购申请，T+1日确认份额，QDII基金为T+2日确认。\n"
    "基金赎回到账需要多长时间?\t货币基金T+0快速赎回，债券基金T+2到T+3到账，股票基金T+3到T+5到账。\n"
    "公司的客服电话是多少?\t客户服务热线为400-XXX-XXXX，服务时间为每天7:00-22:00。\n"
)
FIRST_FAQ_QUERY = "基金申购后多久确认?\n问：基金申购后多久确认?\n答：交易日15:00前提交的申购申请，T+1日确认份额，QDII基金为T+2日确认。"


def new_key() -> str:
    return "t-" + uuid.uuid4().hex[:10]


async def put(service, text, *, ktype="政策法规", scope=None, key=None, filename="规定.md", title=None):
    return await service.upload(
        filename=filename,
        data=text.encode(),
        knowledge_type=ktype,
        uploaded_by=None,
        doc_key=key or new_key(),
        title=title,
        access_scope=scope,
        create_if_missing=True,
    )


async def put_faq(service, scope=None):
    return await put(service, FAQ_TEXT, ktype="FAQ", scope=scope, filename="高频问答对.txt")


def sections(prefix: str, n: int = 8) -> str:
    return "\n".join(
        f"## {prefix}第{i}节\n{prefix}第{i}节的内容：基金产品的说明与风险提示编号{i}。\n" for i in range(n)
    )


def test_default_collection_parameters():
    assert (SPECS["faq"].top_k, SPECS["faq"].min_score) == (3, 0.75)
    for name in ("product", "policy"):
        assert (SPECS[name].top_k, SPECS[name].min_score) == (5, 0.65)
    assert SPECS["faq"].index_type == "HNSW" and SPECS["product"].index_type == "IVF_FLAT"


# ---------------------------------------------------------------- 命中与阈值
async def test_faq_hit_fields_and_score(service, retriever):
    res = await put_faq(service)
    assert res.chunk_count == 3 and res.milvus_collection == "fin_faq_collection"
    out = await retriever.retrieve(FIRST_FAQ_QUERY, collection="faq")
    assert out.degraded == [] and not out.below_threshold
    top = out.hits[0]
    assert top.score == pytest.approx(1.0, abs=1e-4)
    assert (top.source, top.source_id, top.collection, top.chunk_index) == ("高频问答对.txt", res.id, "faq", 0)
    assert top.title == "基金申购后多久确认?"
    assert top.content.startswith("问：基金申购后多久确认?\n答：")
    assert top.doc_key == res.doc_key
    assert top.version == res.version
    assert top.access_scope == "公开"


@pytest.mark.parametrize("hybrid_enabled", [False, True], ids=["仅向量", "混合"])
async def test_short_question_ranks_matching_faq_first(service, retriever, hybrid_enabled):
    retriever._hybrid_enabled = hybrid_enabled
    await put_faq(service)
    out = await retriever.retrieve("基金申购后多久确认", collection="faq", min_score=0.1)
    assert any(h.chunk_index == 0 for h in out.hits[:3])
    if not hybrid_enabled:
        assert out.hits[0].chunk_index == 0
        assert all(h.score is not None for h in out.hits)
        assert [h.score for h in out.hits] == sorted((h.score for h in out.hits), reverse=True)


async def test_below_threshold_when_nothing_passes(service, retriever):
    await put_faq(service)
    unrelated = await retriever.retrieve("今天天气怎么样呢", collection="faq")
    assert unrelated.hits == [] and unrelated.below_threshold and unrelated.degraded == []
    # 有候选但低于阈值：把阈值提到 0.99999 以上，非完全相同的问法过不了
    strict = await retriever.retrieve("基金申购后多久确认", collection="faq", min_score=0.99999)
    assert strict.hits == [] and strict.below_threshold
    loose = await retriever.retrieve("基金申购后多久确认", collection="faq", min_score=0.0)
    assert loose.hits and not loose.below_threshold


async def test_empty_collection_means_below_threshold(retriever, embedder):
    out = await retriever.retrieve("anything about funds", collection="product")
    assert out.hits == [] and out.below_threshold


async def test_top_k_defaults_and_override(service, retriever):
    await put_faq(service)
    await put(service, "## 基金A\n基金A说明。\n" * 0 + sections("基金"), ktype="产品说明")
    faq = await retriever.retrieve("基金", collection="faq", min_score=0.0)
    product = await retriever.retrieve("基金", collection="product", min_score=0.0)
    assert len(faq.hits) == 3 and len(product.hits) == 5
    assert len((await retriever.retrieve("基金", collection="product", top_k=2, min_score=0.0)).hits) == 2


@pytest.mark.parametrize("hybrid_enabled", [False, True], ids=["仅向量", "混合"])
async def test_all_collections_merged_and_sorted_by_score(service, retriever, hybrid_enabled, monkeypatch):
    import app.ai.rag.retrieval.retriever as retrieval_module

    retriever._hybrid_enabled = hybrid_enabled
    fused = []
    original_fuse = retrieval_module.rrf_fuse

    def record_fusion(*args, **kwargs):
        result = original_fuse(*args, **kwargs)
        fused[:] = result
        return result

    monkeypatch.setattr(retrieval_module, "rrf_fuse", record_fusion)
    await put_faq(service)
    await put(service, sections("产品"), ktype="产品说明")
    pol = await put(
        service, "## 适当性\n产品风险等级必须小于或等于客户风险承受能力，否则需要二次确认。", ktype="政策法规"
    )
    q = "适当性\n产品风险等级必须小于或等于客户风险承受能力，否则需要二次确认。"
    out = await retriever.retrieve(q, min_score=0.0)
    assert out.hits[0].source_id == pol.id and out.hits[0].collection == "policy"
    if hybrid_enabled:
        assert out.hits == fused[:5]
        vector_sources = {h.source_id for h in out.hits if h.chunk_index is not None}
        assert not any(h.source_id in vector_sources for h in out.hits if h.chunk_index is None)
        assert len({(h.source_id, h.chunk_index) for h in out.hits if h.chunk_index is not None}) == sum(
            h.chunk_index is not None for h in out.hits
        )
    else:
        scores = [h.score for h in out.hits]
        assert scores == sorted(scores, reverse=True)
    assert len({h.collection for h in out.hits}) >= 2  # 不同集合的命中合并在一起
    assert len(out.hits) <= 5
    assert len((await retriever.retrieve(q, min_score=0.0, top_k=2)).hits) == 2


# ---------------------------------------------------------------- 访问范围
async def test_internal_documents_only_for_staff(service, retriever):
    text = "## 入职\n新员工入职第一天需要领取工牌并完成信息安全培训。"
    internal = await put(service, text, ktype="操作指南", scope="内部", filename="公司新人指南.md")
    q = "入职\n新员工入职第一天需要领取工牌并完成信息安全培训。"
    assert (await retriever.retrieve(q, access_scopes=PUBLIC_ONLY)).hits == []
    staff = await retriever.retrieve(q, access_scopes=ALL_SCOPES)
    assert [h.source_id for h in staff.hits][:1] == [internal.id]
    assert staff.hits[0].collection == "policy"


async def test_default_scope_is_public_only(service, retriever):
    text = "## 保密\n内部审批流程由合规部负责。"
    await put(service, text, scope="内部")
    out = await retriever.retrieve("保密\n内部审批流程由合规部负责。")
    assert out.hits == []


# ---------------------------------------------------------------- 版本切换
@pytest.mark.parametrize("hybrid_enabled", [False, True], ids=["仅向量", "混合"])
async def test_version_switch_hides_old_chunks(service, retriever, db_session, redis_knowledge, hybrid_enabled):
    retriever._hybrid_enabled = hybrid_enabled
    key = new_key()
    old_text = "## 条款\n旧版规定：单笔转账限额五万元，超过需要书面申请。"
    new_text = "## 条款\n新版规定：单笔转账限额二十万元，超过需要双人复核。"
    v1 = await put(service, old_text, key=key)
    assert v1.version == "v1" and await redis_knowledge.get(f"knowledge:version:{key}") == "v1"
    v2 = await put(service, new_text, key=key)
    assert v2.version == "v2" and v2.id != v1.id
    assert await redis_knowledge.get(f"knowledge:version:{key}") == "v2"

    rows = {
        r.version: r
        for r in (await db_session.scalars(select(FinKnowledgeMeta).where(FinKnowledgeMeta.doc_key == key))).all()
    }
    assert (rows["v1"].status, rows["v2"].status) == ("过期", "有效")
    assert await service.store.count_by_source("policy", v1.id) == 0
    assert await service.store.count_by_source("policy", v2.id) == 1

    out = await retriever.retrieve("条款\n新版规定：单笔转账限额二十万元，超过需要双人复核。", collection="policy")
    assert [h.source_id for h in out.hits] == [v2.id]
    old = await retriever.retrieve(
        "条款\n旧版规定：单笔转账限额五万元，超过需要书面申请。", collection="policy", min_score=0.9
    )
    assert old.hits == []

    # 即使旧版本的向量因为删除失败还留在库里，也会按 MySQL 状态过滤掉
    await service.store.insert(
        "policy",
        [
            VectorRow(
                "条款\n旧版规定",
                hash_vector("条款\n旧版规定：单笔转账限额五万元，超过需要书面申请。"),
                v1.id,
                "公开",
                {},
            )
        ],
    )
    again = await retriever.retrieve(
        "条款\n旧版规定：单笔转账限额五万元，超过需要书面申请。", collection="policy", min_score=0.9
    )
    assert again.hits == []


async def test_same_content_is_rejected_and_nothing_changes(service, db_session):
    key = new_key()
    await put(service, "## 甲\n同一份内容。", key=key)
    with pytest.raises(UnchangedContentError) as exc:
        await put(service, "## 甲\n同一份内容。", key=key)
    assert exc.value.message == "内容未变化"
    count = len((await db_session.scalars(select(FinKnowledgeMeta).where(FinKnowledgeMeta.doc_key == key))).all())
    assert count == 1


async def test_new_version_keeps_scope_and_type_rules(service):
    key = new_key()
    await put(service, "## 甲\n内部资料第一版。", key=key, ktype="操作指南", scope="内部")
    v2 = await put(service, "## 甲\n内部资料第二版。", key=key, ktype="操作指南")  # 没传 scope：沿用内部
    assert v2.version == "v2"
    with pytest.raises(BadRequestError):
        await put(service, "## 甲\n换了类型。", key=key, ktype="政策法规")
    with pytest.raises(NotFoundError):
        await service.upload(
            filename="x.md", data=b"# a\nb", knowledge_type="政策法规", uploaded_by=None, doc_key="t-nonexistent"
        )


async def test_expiry_defaults(service, db_session):
    from datetime import datetime, timedelta

    pol = await put(service, "## 甲\n政策。", ktype="政策法规")
    prod = await put(service, "## 甲\n产品。", ktype="产品说明")
    faq = await put(service, "问\t答", ktype="FAQ", filename="q.txt")
    rows = {
        r.id: r
        for r in (
            await db_session.scalars(select(FinKnowledgeMeta).where(FinKnowledgeMeta.id.in_([pol.id, prod.id, faq.id])))
        ).all()
    }
    now = datetime.now()
    assert abs((rows[pol.id].expire_at - now) - timedelta(days=365)) < timedelta(minutes=5)
    assert abs((rows[prod.id].expire_at - now) - timedelta(days=183)) < timedelta(minutes=5)
    assert rows[faq.id].expire_at is None
    assert rows[pol.id].content and rows[pol.id].embedding_model == "fake-embedding"
    assert len(rows[pol.id].content_hash) == 64


# ---------------------------------------------------------------- 删除
async def test_delete_side_effects(service, retriever, db_session, storage, redis_knowledge):
    key = new_key()
    res = await put(service, sections("删除测试", 4), key=key, ktype="产品说明")
    assert res.chunk_count == 4
    meta = await db_session.get(FinKnowledgeMeta, res.id)
    object_key = meta.minio_path.split("/", 1)[1]
    assert object_key in storage.objects and "删除测试" not in object_key

    out = await service.delete(res.id)
    assert (out.id, out.status, out.deleted_vectors) == (res.id, "过期", 4)
    meta = await db_session.get(FinKnowledgeMeta, res.id, populate_existing=True)
    assert meta.status == "过期"
    assert await service.store.count_by_source("product", res.id) == 0
    assert meta.minio_path.startswith("wealth-docs/archive/") and object_key in storage.archived
    assert await redis_knowledge.get(f"knowledge:version:{key}") is None
    assert (await retriever.retrieve("删除测试第1节", collection="product", min_score=0.0)).hits == []

    again = await service.delete(res.id)  # 重复删除安全
    assert again.deleted_vectors == 0
    with pytest.raises(NotFoundError):
        await service.delete(2**62)


async def test_ingest_failure_leaves_no_active_version(db_session, embedder, mem_store, storage, redis_knowledge):
    from tests.rag.conftest import make_service

    svc = make_service(db_session, embedder, mem_store, storage, redis_knowledge)
    key = new_key()
    await put(svc, "## 甲\n第一版。", key=key)
    mem_store.fail = True  # 第二版的向量写入失败
    with pytest.raises(Exception):  # noqa: B017, PT011
        await put(svc, "## 甲\n第二版有不同内容。", key=key)
    mem_store.fail = False
    rows = {
        r.version: r
        for r in (await db_session.scalars(select(FinKnowledgeMeta).where(FinKnowledgeMeta.doc_key == key))).all()
    }
    assert rows["v1"].status == "有效" and rows["v2"].status == "过期"  # 草稿被标为过期，旧有效版本不受影响
    assert await redis_knowledge.get(f"knowledge:version:{key}") == "v1"
    assert len(mem_store.rows["policy"]) == 1

    embedder.fail = True  # Embedding 失败：什么都不落库
    before = len((await db_session.scalars(select(FinKnowledgeMeta))).all())
    with pytest.raises(Exception):  # noqa: B017, PT011
        await put(svc, "## 甲\n第三版。", key=key)
    assert len((await db_session.scalars(select(FinKnowledgeMeta))).all()) == before


# ---------------------------------------------------------------- 脱敏
async def test_query_is_masked_before_embedding(service, retriever, embedder):
    await put_faq(service)
    await retriever.retrieve("我的手机号13812345678，想问基金申购后多久确认", collection="faq")
    sent = embedder.query_calls[-1]
    assert "13812345678" not in sent and "<PHONE_1" in sent and "基金申购" in sent


async def test_blank_query_skips_embedding(retriever, embedder):
    out = await retriever.retrieve("   ")
    assert out.hits == [] and out.below_threshold and embedder.query_calls == []


# ---------------------------------------------------------------- 降级（内存向量库）
@pytest.fixture
async def seeded(db_session, embedder, mem_store, storage, redis_knowledge):
    from tests.rag.conftest import make_service

    svc = make_service(db_session, embedder, mem_store, storage, redis_knowledge)
    faq = await put_faq(svc)
    internal = await put(
        svc,
        "## 内部口径\n内部口径：大额转账的复核要求由合规部解释。",
        ktype="操作指南",
        scope="内部",
        filename="内部.md",
    )
    return svc, faq, internal


async def test_milvus_error_falls_back_to_keyword(seeded, db_session, embedder, mem_store):
    _, faq, _ = seeded
    mem_store.fail = True
    out = await make_retriever(db_session, embedder, mem_store).retrieve("基金申购后多久确认", collection="faq")
    assert out.degraded == ["milvus"] and not out.below_threshold
    hit = out.hits[0]
    assert hit.score is not None and 0 < hit.score <= 1 and hit.source_id == faq.id and hit.collection == "faq" and hit.chunk_index is None
    assert "申购" in hit.content and len(hit.content) <= 200
    # 关键词降级也要带来源元数据，来源可回查
    assert hit.doc_key == faq.doc_key and hit.version == faq.version and hit.access_scope == "公开"


async def test_milvus_timeout_falls_back(seeded, db_session, embedder, mem_store):
    mem_store.delay = 1.0
    r = make_retriever(db_session, embedder, mem_store, MILVUS_TIMEOUT_SECONDS=0.05)
    t0 = time.perf_counter()
    out = await r.retrieve("基金申购后多久确认", collection="faq")
    assert time.perf_counter() - t0 < 0.8
    assert out.degraded == ["milvus"] and out.hits and 0 < out.hits[0].score <= 1


async def test_embedding_error_and_timeout_fall_back(seeded, db_session, embedder, mem_store):
    embedder.fail = True
    out = await make_retriever(db_session, embedder, mem_store).retrieve("基金申购后多久确认", collection="faq")
    assert out.degraded == ["embedding"] and out.hits
    embedder.fail, embedder.delay = False, 1.0
    r = make_retriever(db_session, embedder, mem_store, EMBEDDING_TIMEOUT_SECONDS=0.05)
    out = await r.retrieve("基金申购后多久确认", collection="faq")
    assert out.degraded == ["embedding"] and out.hits


async def test_fallback_respects_scope_status_and_no_match(seeded, db_session, embedder, mem_store):
    svc, faq, internal = seeded
    mem_store.fail = True
    r = make_retriever(db_session, embedder, mem_store)
    q = "大额转账的复核要求"
    assert (await r.retrieve(q, access_scopes=PUBLIC_ONLY)).hits == []
    staff = await r.retrieve(q, access_scopes=ALL_SCOPES)
    assert [h.source_id for h in staff.hits] == [internal.id]
    mem_store.fail = False
    await svc.delete(faq.id)
    mem_store.fail = True
    assert (await r.retrieve("基金申购后多久确认", collection="faq")).hits == []
    nothing = await r.retrieve("zzzqqq完全无关")
    assert nothing.hits == [] and nothing.below_threshold and nothing.degraded == ["milvus"]


async def test_like_wildcards_in_query_are_escaped(seeded, db_session, embedder, mem_store):
    mem_store.fail = True
    r = make_retriever(db_session, embedder, mem_store)
    assert (await r.retrieve("%%__%%")).hits == []


def test_retriever_matches_contract_signature(db_session, embedder, mem_store):
    import inspect

    from app.ai.rag.contract import Retriever as Contract

    impl = inspect.signature(make_retriever(db_session, embedder, mem_store).retrieve)
    spec = inspect.signature(Contract.retrieve)
    assert [(p.name, p.kind, p.default) for p in list(impl.parameters.values())] == [
        (p.name, p.kind, p.default) for p in list(spec.parameters.values())[1:]
    ]


# ---------------------------------------------------------------- 降级（真实 Milvus）
async def test_real_milvus_timeout_falls_back(milvus_store, service_milvus_seed):
    db_session, embedder = service_milvus_seed
    r = make_retriever(db_session, embedder, milvus_store, MILVUS_TIMEOUT_SECONDS=0.001)
    out = await r.retrieve("基金申购后多久确认", collection="faq")
    assert out.degraded == ["milvus"] and out.hits and 0 < out.hits[0].score <= 1


async def test_unreachable_milvus_falls_back(service_milvus_seed):
    db_session, embedder = service_milvus_seed
    s = get_settings().model_copy(update={"MILVUS_URI": "http://127.0.0.1:1", "MILVUS_TIMEOUT_SECONDS": 0.3})
    dead = MilvusVectorStore(s)
    r = make_retriever(db_session, embedder, dead, MILVUS_TIMEOUT_SECONDS=0.3)
    t0 = time.perf_counter()
    out = await r.retrieve("基金申购后多久确认", collection="faq")
    assert time.perf_counter() - t0 < 3
    assert out.degraded == ["milvus"] and out.hits


@pytest.fixture
async def service_milvus_seed(db_session, embedder, milvus_store, storage, redis_knowledge):
    if milvus_store is None:
        pytest.skip("Milvus 不可用")
    from tests.rag.conftest import TrackedStore, make_service

    tracked = TrackedStore(milvus_store)
    svc = make_service(db_session, embedder, tracked, storage, redis_knowledge)
    await put_faq(svc)
    yield db_session, embedder
    await tracked.cleanup()
