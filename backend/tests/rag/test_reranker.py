"""百炼重排请求与失败处理，全部使用替身传输层。"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr

from app.ai.rag.retrieval.reranker import DashScopeReranker, RerankError
from app.core.config import get_settings


def settings(**updates):
    return get_settings().model_copy(update={"DASHSCOPE_API_KEY": SecretStr("sk-test"), **updates})


async def test_request_and_scores_in_input_order():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"output": {"results": [
            {"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.2}
        ]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        scores = await DashScopeReranker(settings(), client).rerank("脱敏问题", ["片段甲", "片段乙"])
    assert scores == [0.2, 0.9]
    request = seen[0]
    assert request.url.path == "/api/v1/services/rerank/text-rerank/text-rerank"
    assert request.headers["authorization"] == "Bearer sk-test"
    assert json.loads(request.content) == {
        "model": "gte-rerank-v2",
        "input": {"query": "脱敏问题", "documents": ["片段甲", "片段乙"]},
        "parameters": {"top_n": 2, "return_documents": False},
    }


@pytest.mark.parametrize("status", [401, 429, 500])
async def test_http_failure_does_not_retry_or_expose_body(status):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(status, text="敏感内容")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RerankError) as error:
            await DashScopeReranker(settings(), client).rerank("问题", ["片段"])
    assert calls == 1
    assert "敏感内容" not in str(error.value)


async def test_total_timeout_raises_rerank_error():
    async def handler(request):
        await asyncio.sleep(0.1)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RerankError):
            await DashScopeReranker(settings(), client, timeout_s=0.01).rerank("问题", ["片段"])


@pytest.mark.parametrize("results", [[], [{"index": 1, "relevance_score": 0.3}], [{"index": 0, "relevance_score": "0.3"}], [{"index": 0, "relevance_score": 0.3}, {"index": 0, "relevance_score": 0.4}]])
async def test_invalid_response_raises_rerank_error(results):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"output": {"results": results}}))) as client:
        with pytest.raises(RerankError):
            await DashScopeReranker(settings(), client).rerank("问题", ["片段"])


async def test_empty_documents_skip_request_and_missing_key_fails():
    reranker = DashScopeReranker(settings(DASHSCOPE_API_KEY=SecretStr("")))
    assert await reranker.rerank("问题", []) == []
    with pytest.raises(RerankError, match="DASHSCOPE_API_KEY"):
        await reranker.rerank("问题", ["片段"])
