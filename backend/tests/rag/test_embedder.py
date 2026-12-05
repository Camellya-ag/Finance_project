"""DashScopeEmbedder：请求格式、分批、超时参数、失败转 EmbeddingError。用 httpx.MockTransport，不联网。"""

from __future__ import annotations

import json

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from app.ai.rag.embeddings import DashScopeEmbedder, EmbeddingError
from app.core.config import get_settings

BASE = "https://dashscope.example/compatible-mode/v1"


def settings(**kw):
    return get_settings().model_copy(
        update={"DASHSCOPE_API_KEY": SecretStr("sk-test"), "DASHSCOPE_BASE_URL": BASE, **kw}
    )


def make(handler, **kw):
    s = settings(**kw)
    client = AsyncOpenAI(
        api_key="sk-test",
        base_url=BASE,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return DashScopeEmbedder(s, client=client)


def ok_response(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    texts = body["input"]
    # LangChain OpenAIEmbeddings 按服务端返回顺序拼接（不再按 index 重排），mock 按正序返回
    data = [
        {"object": "embedding", "index": i, "embedding": [float(i)] + [0.0] * (body["dimensions"] - 1)}
        for i in range(len(texts))
    ]
    return httpx.Response(
        200,
        json={"object": "list", "model": body["model"], "data": data, "usage": {"prompt_tokens": 1, "total_tokens": 1}},
    )


async def test_request_shape_and_batching():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return ok_response(request)

    emb = make(handler, EMBEDDING_BATCH_SIZE=4)
    vectors = await emb.embed_documents([f"文本{i}" for i in range(10)])
    assert len(vectors) == 10 and all(len(v) == 1024 for v in vectors)
    assert [v[0] for v in vectors[:4]] == [0.0, 1.0, 2.0, 3.0]  # 批内顺序正确
    assert [len(json.loads(r.content)["input"]) for r in seen] == [4, 4, 2]
    req = seen[0]
    assert req.url.path.endswith("/compatible-mode/v1/embeddings")
    body = json.loads(req.content)
    assert body["model"] == "text-embedding-v3" and body["dimensions"] == 1024
    assert req.headers["authorization"] == "Bearer sk-test"


async def test_query_uses_single_input():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return ok_response(request)

    vec = await make(handler).embed_query("基金申购后多久确认")
    assert len(vec) == 1024 and seen[0]["input"] == ["基金申购后多久确认"]


@pytest.mark.parametrize("status", [401, 429, 500])
async def test_http_errors_become_embedding_error(status):
    emb = make(lambda request: httpx.Response(status, json={"error": {"message": "x", "type": "t"}}))
    with pytest.raises(EmbeddingError):
        await emb.embed_query("q")


async def test_wrong_dimension_is_rejected():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "m",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    with pytest.raises(EmbeddingError):
        await make(handler).embed_query("q")


async def test_missing_key_fails_clearly_without_network():
    emb = DashScopeEmbedder(get_settings().model_copy(update={"DASHSCOPE_API_KEY": SecretStr("")}))
    with pytest.raises(EmbeddingError, match="DASHSCOPE_API_KEY"):
        await emb.embed_query("q")
    with pytest.raises(EmbeddingError, match="DASHSCOPE_API_KEY"):
        await emb.embed_documents(["x"])


async def test_underlying_component_is_langchain():
    """OQ-39：Embedding 组件用 langchain-openai 的 OpenAIEmbeddings，不直接调 openai SDK。"""
    from langchain_openai import OpenAIEmbeddings

    emb = make(ok_response)
    inner = emb._get_embeddings()  # noqa: SLF001
    assert isinstance(inner, OpenAIEmbeddings)
    assert inner.chunk_size == get_settings().EMBEDDING_BATCH_SIZE
    assert inner.max_retries == 0  # 检索预算不重试，失败直接降级
