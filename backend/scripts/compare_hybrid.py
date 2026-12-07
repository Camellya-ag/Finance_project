"""只读对比三档检索及知识回答；不启动服务、不写业务数据。"""

from __future__ import annotations

import asyncio
import json
import math
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ai.llm.client import get_llm_client  # noqa: E402
from app.ai.prompts.customer import FALLBACK_MARKER, KNOWLEDGE_SYSTEM  # noqa: E402
from app.ai.rag.factory import get_embedder, get_vector_store  # noqa: E402
from app.ai.rag.retrieval import config  # noqa: E402
from app.ai.rag.retrieval.retriever import RagRetriever  # noqa: E402
from app.core.database import dispose_engines  # noqa: E402
from scripts.eval_customer import fact_hit, normalize  # noqa: E402


def load_cases() -> dict:
    path = Path(__file__).resolve().parents[1] / "tests/rag/customer_eval_cases.json"
    return json.loads(path.read_text(encoding="utf-8"))


async def main(data: dict) -> None:
    cases = data["cases"] + data["keyword_cases"]
    modes = {
        "仅向量": RagRetriever(get_embedder(), get_vector_store(), hybrid_enabled=False),
        "混合": RagRetriever(get_embedder(), get_vector_store(), hybrid_enabled=True, rerank_enabled=False),
        "混合加重排": RagRetriever(get_embedder(), get_vector_store(), hybrid_enabled=True, rerank_enabled=True),
    }
    records = []
    # 保留重排最高分，之后可对同一批结果应用不同阈值，避免只看到已过滤结果。
    config.RERANK_SCORE_THRESHOLD = -1.0
    for mode, retriever in modes.items():
        for case in cases:
            collection = "policy" if case["kind"] == "policy" else "product"
            started = time.perf_counter()
            result = await retriever.retrieve(case["question"], collection=collection)
            elapsed = time.perf_counter() - started
            score = result.hits[0].rerank_score if result.hits else None
            references = "\n\n".join(f"资料《{h.source}》：{h.content}" for h in result.hits)
            answer = ""
            if result.hits and not result.below_threshold:
                try:
                    reply = await get_llm_client().chat([
                        {"role": "system", "content": KNOWLEDGE_SYSTEM.format(references=references)},
                        {"role": "user", "content": case["question"]},
                    ])
                    answer = reply.content.strip()
                except Exception as exc:  # noqa: BLE001
                    answer = f"[ERROR:{type(exc).__name__}]"
            absent = not answer or FALLBACK_MARKER in answer
            normalized = normalize(answer)
            source_ok = any(h.source == case.get("source") for h in result.hits)
            facts_ok = all(fact_hit(normalized, f, case.get("fact_alternatives", {})) for f in case.get("facts", []))
            records.append({
                "mode": mode, "id": case["id"], "kind": case["kind"],
                "elapsed_s": round(elapsed, 4), "first_source_id": result.hits[0].source_id if result.hits else None,
                "score": score, "degraded": result.degraded, "fallback": absent,
                "correct": (not absent and source_ok and facts_ok) if case["kind"] != "out_of_kb" else absent,
                "answer": answer,
            })
            print(json.dumps(records[-1], ensure_ascii=False), flush=True)
    timings = []
    runner = modes["混合加重排"]
    await runner.retrieve("购买理财产品前需要做风险评估吗？", collection="policy")
    for _ in range(10):
        start = time.perf_counter()
        result = await runner.retrieve("购买理财产品前需要做风险评估吗？", collection="policy")
        timings.append({"seconds": round(time.perf_counter() - start, 4), "degraded": result.degraded})
    print(json.dumps({"p90_seconds": sorted(x["seconds"] for x in timings)[math.ceil(len(timings) * 0.9) - 1],
                      "timings": timings}, ensure_ascii=False), flush=True)
    for retriever in modes.values():
        await retriever._reranker.aclose()  # noqa: SLF001 - 评测结束时释放自建连接池
    await dispose_engines()


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main(load_cases()))
