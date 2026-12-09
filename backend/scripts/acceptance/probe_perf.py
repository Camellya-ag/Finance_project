"""验收复现第十五批：性能粗测与 10 会话并发（FR-808、NFR 性能）。"""

from __future__ import annotations

import concurrent.futures
import statistics
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx  # noqa: E402

BASE = "http://127.0.0.1:8010"
ATONG_ID = 290425


def login(client: httpx.Client, username: str) -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": "Test@1234"})
    return resp.json()["data"]["access_token"]


def timed(fn, n: int, label: str) -> None:
    samples = []
    errors = 0
    for _ in range(n):
        start = time.perf_counter()
        try:
            fn()
            samples.append((time.perf_counter() - start) * 1000)
        except Exception:
            errors += 1
    if samples:
        samples.sort()
        p50 = statistics.median(samples)
        p90 = samples[int(len(samples) * 0.9) - 1] if len(samples) >= 10 else samples[-1]
        print(f"  {label}: n={len(samples)} 错误={errors} p50={p50:.0f}ms p90={p90:.0f}ms max={samples[-1]:.0f}ms")
    else:
        print(f"  {label}: 全部失败 errors={errors}")


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=180) as client:
        customer = login(client, "atong")
        advisor = login(client, "advisor_li")
        headers = {"Authorization": f"Bearer {customer}"}
        headers_adv = {"Authorization": f"Bearer {advisor}"}

        print("【P-Perf 接口性能（各 8 次）】")
        timed(lambda: client.post("/api/auth/login", json={"username": "atong", "password": "Test@1234"}), 8, "登录")
        timed(lambda: client.get("/api/notifications", headers=headers), 8, "通知列表")
        timed(lambda: client.get("/api/product/list", headers=headers_adv, params={"page_size": 20}), 8, "产品列表")
        timed(lambda: client.get("/api/profile/290425", headers=headers), 8, "画像查询")

        print()
        print("【P-Chat 对话性能（各 3 次，LLM 在环）】")

        def chat_once():
            body = {"agent_type": "customer", "session_id": uuid.uuid4().hex,
                    "message": "查询我的持仓", "customer_id": ATONG_ID}
            resp = client.post("/api/chat", json=body, headers=headers, timeout=120)
            if resp.json().get("code") != 200:
                raise RuntimeError("chat failed")

        timed(chat_once, 3, "客服问答（持仓）")

        print()
        print("【P-Conc 10 会话并发（FR-808，各发 1 句客服问答）】")

        def one_session(i):
            body = {"agent_type": "customer", "session_id": uuid.uuid4().hex,
                    "message": "什么是适当性管理", "customer_id": ATONG_ID}
            start = time.perf_counter()
            try:
                resp = client.post("/api/chat", json=body, headers=headers, timeout=180)
                code = resp.json().get("code")
                return (time.perf_counter() - start) * 1000, code
            except Exception as exc:
                return (time.perf_counter() - start) * 1000, f"ERR {type(exc).__name__}"

        start_all = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(one_session, range(10)))
        total = (time.perf_counter() - start_all) * 1000
        oks = [r for r in results if r[1] == 200]
        errs = [r for r in results if r[1] != 200]
        print(f"  成功 {len(oks)}/10，失败 {len(errs)}，总耗时 {total:.0f}ms")
        if errs:
            for ms, code in errs[:5]:
                print(f"    失败: {code} ({ms:.0f}ms)")
        if oks:
            times = sorted(r[0] for r in oks)
            print(f"  成功请求耗时 p50={times[len(times)//2]:.0f}ms max={times[-1]:.0f}ms")


if __name__ == "__main__":
    main()
