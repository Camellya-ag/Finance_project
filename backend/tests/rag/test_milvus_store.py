"""MilvusVectorStore：集合结构与索引参数按表设计第七节；只操作带测试前缀的临时集合。"""

from __future__ import annotations

import pytest
from pymilvus import DataType

from app.ai.rag.contract import COLLECTION_TABLE
from app.ai.rag.retrieval import MilvusVectorStore, VectorRow
from app.ai.rag.retrieval.vector_store import VectorStoreError
from tests.rag.fakes import hash_vector


@pytest.fixture
def mstore(milvus_store):
    if milvus_store is None:
        pytest.skip("Milvus 不可用")
    return milvus_store


@pytest.mark.parametrize(
    ("collection", "index_type", "params"),
    [
        ("faq", "HNSW", {"M": "16", "efConstruction": "200"}),
        ("product", "IVF_FLAT", {"nlist": "32"}),
        ("policy", "IVF_FLAT", {"nlist": "32"}),
    ],
)
def test_collection_schema_and_index(mstore, collection, index_type, params):
    name = mstore.collection_name(collection)
    assert name.endswith(COLLECTION_TABLE[collection])
    client = mstore.client
    fields = {f["name"]: f for f in client.describe_collection(name)["fields"]}
    assert set(fields) == {"id", "content", "embedding", "source_id", "access_scope", "metadata"}
    assert fields["id"]["type"] == DataType.INT64 and fields["id"]["is_primary"] and fields["id"]["auto_id"]
    assert fields["content"]["type"] == DataType.VARCHAR and fields["content"]["params"]["max_length"] == 8192
    assert fields["embedding"]["type"] == DataType.FLOAT_VECTOR and fields["embedding"]["params"]["dim"] == 1024
    assert fields["source_id"]["type"] == DataType.INT64
    assert fields["access_scope"]["type"] == DataType.VARCHAR and fields["access_scope"]["params"]["max_length"] == 8
    assert fields["metadata"]["type"] == DataType.JSON

    vec = client.describe_index(name, "embedding")
    assert vec["index_type"] == index_type and vec["metric_type"] == "COSINE"
    for k, v in params.items():
        assert str(vec[k]) == v
    assert client.describe_index(name, "source_id")["index_type"] == "INVERTED"


async def test_ensure_is_idempotent_and_does_not_touch_other_collections(mstore):
    before = set(mstore.client.list_collections())
    fresh = MilvusVectorStore(client=mstore.client, name_prefix=mstore._prefix)
    await fresh.ensure_collections()
    await fresh.ensure_collections()
    assert set(mstore.client.list_collections()) == before


async def test_drop_requires_prefix():
    with pytest.raises(VectorStoreError):
        await MilvusVectorStore(name_prefix="").drop_collections()


async def test_insert_search_scope_filter_and_delete(mstore):
    source = 9_000_000_000 + hash("t_milvus_store") % 1000
    rows = [
        VectorRow(
            f"内容{i}", hash_vector(f"内容{i} 基金 风险"), source, "公开" if i % 2 == 0 else "内部", {"chunk_index": i}
        )
        for i in range(4)
    ]
    try:
        assert await mstore.insert("faq", rows) == 4
        assert await mstore.count_by_source("faq", source) == 4
        q = hash_vector("内容0 基金 风险")
        public = await mstore.search("faq", q, limit=10, access_scopes={"公开"}, timeout_s=2)
        assert {h.access_scope for h in public} == {"公开"} and len(public) == 2
        assert public[0].content == "内容0" and public[0].score == pytest.approx(1.0, abs=1e-4)
        assert public[0].metadata["chunk_index"] == 0
        both = await mstore.search("faq", q, limit=10, access_scopes={"公开", "内部"}, timeout_s=2)
        assert len(both) == 4
        assert await mstore.search("faq", q, limit=10, access_scopes=set(), timeout_s=2) == []
        # 其他集合不受影响
        assert await mstore.count_by_source("product", source) == 0
        assert await mstore.delete_by_source("faq", source) == 4
        assert await mstore.count_by_source("faq", source) == 0
        assert await mstore.delete_by_source("faq", source) == 0
    finally:
        await mstore.delete_by_source("faq", source)


async def test_bad_scope_is_rejected(mstore):
    with pytest.raises(VectorStoreError):
        await mstore.insert("faq", [VectorRow("x", hash_vector("x"), 1, "机密", {})])
