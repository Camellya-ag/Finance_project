"""知识库接口（API 2.4）：权限、上传校验、版本、列表、删除、检索。内存向量库与对象存储，库写入随事务回滚。"""

from __future__ import annotations

import uuid

import pytest

from tests.conftest import login

pytestmark = pytest.mark.db

MD = "# 适当性\n## 总则\n产品风险等级必须小于或等于客户风险承受能力。".encode()
INTERNAL_MD = "# 新人指南\n## 入职\n新员工入职第一天需要领取工牌并完成信息安全培训。".encode()
INTERNAL_Q = "入职\n新员工入职第一天需要领取工牌并完成信息安全培训。"


def new_key() -> str:
    return "t-" + uuid.uuid4().hex[:10]


async def headers(client, user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {await login(client, f't_{user}')}"}


def files(data: bytes = MD, name: str = "指南.md"):
    return {"file": (name, data, "application/octet-stream")}


async def upload(client, h, *, data=MD, name="指南.md", **form):
    form.setdefault("knowledge_type", "政策法规")
    return await client.post("/api/knowledge/upload", headers=h, files=files(data, name), data=form)


@pytest.fixture
async def admin_h(rag_client, world):
    return await headers(rag_client, "admin")


# ---------------------------------------------------------------- 权限
@pytest.mark.parametrize("user", ["cust1", "advisor1", "manager1", "risk"])
async def test_non_admin_gets_403_on_management_endpoints(rag_client, world, user):
    h = await headers(rag_client, user)
    assert (await upload(rag_client, h)).status_code == 403
    assert (await rag_client.get("/api/knowledge/list", headers=h)).status_code == 403
    assert (await rag_client.delete("/api/knowledge/1", headers=h)).status_code == 403


async def test_unauthenticated_gets_401(rag_client, world):
    assert (await rag_client.get("/api/knowledge/list")).status_code == 401
    assert (await rag_client.post("/api/knowledge/search", json={"query": "x"})).status_code == 401


# ---------------------------------------------------------------- 上传
async def test_upload_list_and_response_shape(rag_client, admin_h, storage):
    resp = await upload(rag_client, admin_h, title="适当性指南")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert set(data) == {"id", "doc_key", "version", "status", "chunk_count", "milvus_collection"}
    assert (data["version"], data["status"], data["milvus_collection"]) == ("v1", "有效", "fin_policy_collection")
    assert data["chunk_count"] == 1

    listing = (await rag_client.get("/api/knowledge/list", params={"doc_key": data["doc_key"]}, headers=admin_h)).json()
    assert listing["data"]["total"] == 1 and listing["data"]["page_size"] == 20
    item = listing["data"]["items"][0]
    assert item["title"] == "适当性指南" and item["status"] == "有效" and item["access_scope"] == "公开"
    assert item["expire_at"].endswith("+08:00") and "content" not in item and "content_hash" not in item


async def test_list_filters_and_page_size_limit(rag_client, admin_h):
    await upload(rag_client, admin_h, knowledge_type="产品说明")
    data = (await rag_client.get("/api/knowledge/list", params={"knowledge_type": "产品说明"}, headers=admin_h)).json()
    assert all(i["knowledge_type"] == "产品说明" for i in data["data"]["items"])
    assert (await rag_client.get("/api/knowledge/list", params={"page_size": 101}, headers=admin_h)).status_code == 400
    assert (await rag_client.get("/api/knowledge/list", params={"status": "x"}, headers=admin_h)).status_code == 400


async def test_object_name_is_server_generated(rag_client, admin_h, storage):
    resp = await upload(rag_client, admin_h, name="../../etc/passwd.md")
    assert resp.status_code == 200
    key = next(iter(storage.objects))
    assert "etc" not in key and "passwd" not in key and ".." not in key and key.endswith(".md")
    listing = (await rag_client.get("/api/knowledge/list", headers=admin_h)).json()["data"]["items"]
    assert listing[0]["source_file"] == "passwd.md"


async def test_new_version_with_doc_key(rag_client, admin_h):
    first = (await upload(rag_client, admin_h)).json()["data"]
    again = await upload(rag_client, admin_h, data=MD + "\n新增条款。".encode(), doc_key=first["doc_key"])
    assert again.status_code == 200 and again.json()["data"]["version"] == "v2"
    items = (await rag_client.get("/api/knowledge/list", params={"doc_key": first["doc_key"]}, headers=admin_h)).json()[
        "data"
    ]["items"]
    assert {i["version"]: i["status"] for i in items} == {"v1": "过期", "v2": "有效"}


async def test_identical_content_is_rejected(rag_client, admin_h):
    first = (await upload(rag_client, admin_h)).json()["data"]
    resp = await upload(rag_client, admin_h, doc_key=first["doc_key"])
    assert resp.status_code == 400 and resp.json()["message"] == "内容未变化"


async def test_unknown_doc_key_is_404(rag_client, admin_h):
    assert (await upload(rag_client, admin_h, doc_key="t-not-exist")).status_code == 404


@pytest.mark.parametrize(
    ("name", "data", "form"),
    [
        ("big.md", b"a" * (10 * 1024 * 1024 + 1), {}),
        ("run.txt", b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00", {}),  # 二进制冒充 txt
        ("fake.docx", "纯文本冒充 docx".encode(), {}),
        ("a.pdf", b"%PDF-1.4", {}),
        ("empty.md", b"", {}),
        ("a.md", MD, {"knowledge_type": "不存在的类型"}),
        ("a.md", MD, {"access_scope": "机密"}),
        ("a.md", MD, {"doc_key": "../x"}),
        ("faq.txt", "这一行没有制表符".encode(), {"knowledge_type": "FAQ"}),
    ],
)
async def test_upload_validation_returns_400(rag_client, admin_h, name, data, form):
    async def total():
        return (await rag_client.get("/api/knowledge/list", headers=admin_h)).json()["data"]["total"]

    before = await total()
    resp = await upload(rag_client, admin_h, data=data, name=name, **form)
    assert resp.status_code == 400, resp.text
    assert await total() == before


async def test_missing_file_is_400(rag_client, admin_h):
    resp = await rag_client.post("/api/knowledge/upload", headers=admin_h, data={"knowledge_type": "政策法规"})
    assert resp.status_code == 400


async def test_failed_upload_creates_no_rows(rag_client, admin_h):
    before = (await rag_client.get("/api/knowledge/list", headers=admin_h)).json()["data"]["total"]
    await upload(rag_client, admin_h, data=b"%PDF-1.4", name="a.pdf")
    await upload(rag_client, admin_h, data=b"", name="a.md")
    assert (await rag_client.get("/api/knowledge/list", headers=admin_h)).json()["data"]["total"] == before


# ---------------------------------------------------------------- 删除
async def test_delete_returns_summary_and_hides_document(rag_client, admin_h, mem_store):
    created = (await upload(rag_client, admin_h)).json()["data"]
    resp = await rag_client.delete(f"/api/knowledge/{created['id']}", headers=admin_h)
    assert resp.status_code == 200
    assert resp.json()["data"] == {"id": created["id"], "status": "过期", "deleted_vectors": 1}
    assert mem_store.rows["policy"] == []
    item = (await rag_client.get("/api/knowledge/list", params={"doc_key": created["doc_key"]}, headers=admin_h)).json()
    assert item["data"]["items"][0]["status"] == "过期"
    search = await rag_client.post("/api/knowledge/search", headers=admin_h, json={"query": "风险等级", "min_score": 0})
    assert search.json()["code"] == 1002


async def test_delete_unknown_is_404(rag_client, admin_h):
    assert (await rag_client.delete("/api/knowledge/999999999", headers=admin_h)).status_code == 404
    assert (await rag_client.delete("/api/knowledge/abc", headers=admin_h)).status_code == 400


# ---------------------------------------------------------------- 检索
async def test_search_result_shape_and_threshold_code(rag_client, admin_h):
    await upload(rag_client, admin_h)
    q = "总则\n产品风险等级必须小于或等于客户风险承受能力。"
    ok = (await rag_client.post("/api/knowledge/search", headers=admin_h, json={"query": q})).json()
    assert ok["code"] == 200 and ok["data"]["degraded"] == []
    hit = ok["data"]["results"][0]
    assert set(hit) == {
        "content",
        "score",
        "source",
        "source_id",
        "title",
        "chunk_index",
        "collection",
        "doc_key",
        "version",
        "access_scope",
    }
    assert hit["source"] == "指南.md" and hit["collection"] == "policy" and hit["score"] > 0.9
    assert hit["doc_key"] and hit["version"] and hit["access_scope"] == "公开"

    none = await rag_client.post("/api/knowledge/search", headers=admin_h, json={"query": "今天天气怎么样呢"})
    assert none.status_code == 200 and none.json()["code"] == 1002 and none.json()["data"]["results"] == []

    only_faq = await rag_client.post("/api/knowledge/search", headers=admin_h, json={"query": q, "collection": "faq"})
    assert only_faq.json()["code"] == 1002


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 2001},
        {"query": "a", "top_k": 0},
        {"query": "a", "top_k": 21},
        {"query": "a", "min_score": 1.5},
        {"query": "a", "collection": "other"},
        {},
    ],
)
async def test_search_validation(rag_client, world, body):
    h = await headers(rag_client, "cust1")
    assert (await rag_client.post("/api/knowledge/search", headers=h, json=body)).status_code == 400


async def test_customer_never_gets_internal_documents(rag_client, admin_h, world):
    up = await upload(
        rag_client, admin_h, data=INTERNAL_MD, name="公司新人指南.md", knowledge_type="操作指南", access_scope="内部"
    )
    assert up.status_code == 200
    body = {"query": INTERNAL_Q, "min_score": 0}

    customer = await headers(rag_client, "cust1")
    resp = (await rag_client.post("/api/knowledge/search", headers=customer, json=body)).json()
    assert resp["code"] == 1002 and resp["data"]["results"] == []

    for staff in ("advisor1", "manager1", "risk", "admin"):
        h = await headers(rag_client, staff)
        resp = (await rag_client.post("/api/knowledge/search", headers=h, json=body)).json()
        assert resp["code"] == 200, staff
        assert resp["data"]["results"][0]["source"] == "公司新人指南.md"


async def test_customer_search_also_hides_internal_in_degraded_mode(rag_client, admin_h, world, mem_store):
    await upload(
        rag_client, admin_h, data=INTERNAL_MD, name="公司新人指南.md", knowledge_type="操作指南", access_scope="内部"
    )
    mem_store.fail = True
    customer = await headers(rag_client, "cust1")
    resp = (await rag_client.post("/api/knowledge/search", headers=customer, json={"query": "新员工入职第一天"})).json()
    assert resp["code"] == 1002 and resp["data"]["degraded"] == ["milvus"]
    staff = await headers(rag_client, "advisor1")
    resp = (await rag_client.post("/api/knowledge/search", headers=staff, json={"query": "新员工入职第一天"})).json()
    assert resp["code"] == 200 and resp["data"]["degraded"] == ["milvus"]
    # OQ-47：关键词命中按"命中词覆盖率"给 0–1 相对相关度（与向量分不同源，仅供展示排序），不再是 None
    assert 0 < resp["data"]["results"][0]["score"] <= 1


async def test_degraded_when_embedding_fails(rag_client, admin_h, embedder):
    await upload(rag_client, admin_h)
    embedder.fail = True
    resp = (
        await rag_client.post("/api/knowledge/search", headers=admin_h, json={"query": "风险等级与承受能力"})
    ).json()
    assert resp["code"] == 200 and resp["data"]["degraded"] == ["embedding"]
