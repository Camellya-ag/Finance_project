"""单用户预热后测量；NL2SQL 使用结果执行后的 meta 事件近似计时。"""
from __future__ import annotations

import json
import math
import statistics
import time
import uuid
from datetime import datetime
from pathlib import Path

import httpx

OUT = Path(__file__).resolve().parents[3] / "output/05-验收/性能测量.md"
BASE = "http://127.0.0.1:8010"
SCENES = [
    ("RAG 检索", "购买理财产品前需要做风险评估吗？", "rag", "zz_d9_journey_a", None, 2),
    ("NL2SQL 结果集", "按产品风险等级统计在售产品数量", "analyst", "analyst_zhao", None, 3),
    ("客服完整回答", "购买理财产品前需要做风险评估吗？", "customer", "zz_d9_journey_a", 239467, 5),
    ("投顾完整回答", "请介绍资产配置的一般原则", "advisor", "advisor_li", 239467, 5),
    ("业务操作完整回答", "查一下债券基金", "operator", "advisor_li", 239467, 5),
    ("风控完整回答", "帮我查一下旅程甲的预警", "risk", "risk_qian", 239467, 5),
]


def login(client, username):
    response = client.post("/api/auth/login", json={"username": username, "password": "Test@1234"})
    obj = response.json()
    if obj.get("code") != 200:
        raise RuntimeError(f"{username} 登录失败，HTTP {response.status_code}，code={obj.get('code')}")
    return obj["data"]["access_token"]


def measure(client, scene, token):
    _, question, agent, _, cid, _ = scene
    headers = {"Authorization": f"Bearer {token}"}
    start = time.perf_counter()
    if agent == "rag":
        response = client.post("/api/knowledge/search", headers=headers, json={"query": question, "top_k": 5})
        elapsed = time.perf_counter() - start
        body = response.json()
        if body.get("code") != 200 or not body.get("data", {}).get("results"):
            raise RuntimeError(f"检索无结果或失败，code={body.get('code')}")
        return elapsed, None
    payload = {"agent_type": agent, "session_id": uuid.uuid4().hex, "message": question}
    if cid:
        payload["customer_id"] = cid
    meta, first, done, final, event, error = None, None, None, None, "", None
    with client.stream("POST", "/api/chat/stream", headers=headers, json=payload) as response:
        if response.status_code != 200:
            raise RuntimeError(f"流接口 HTTP {response.status_code}")
        for line in response.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                text = line[6:]
                now = time.perf_counter() - start
                if text == "[DONE]":
                    done = now
                    break
                if event == "meta":
                    meta = now
                elif event == "delta" and first is None:
                    first = now
                elif event == "final":
                    final = json.loads(text)
                elif event == "error":
                    error = text
    if error or done is None or final is None:
        raise RuntimeError(f"流未成功完成：{error or '缺少 final 或 DONE'}")
    if agent == "analyst":
        if not final.get("sql") or final.get("query_result") is None or meta is None:
            raise RuntimeError("数据分析未返回 SQL 和结果集")
        return meta, first
    if not final.get("reply") or final.get("degraded") or final.get("intent") == "clarify":
        raise RuntimeError("回答为空、发生降级或返回追问")
    required_intent = {"operator": "产品查询", "risk": "查预警"}.get(agent)
    if required_intent and final.get("intent") != required_intent:
        raise RuntimeError(f"意图不符：{final.get('intent')}")
    return done, first


def render(rows):
    lines = ["# 性能测量", "", f"时间：{datetime.now():%Y-%m-%d %H:%M:%S}；本脚本串行、各预热一次、每场景连续 10 次。",
             "无法确认同一服务没有其他会话并发访问；登录和对话会产生正常的登录时间及对话归档写入。",
             "P90 采用最近秩法（排序后第 9 项）。所有时间单位为秒。", "",
             "NL2SQL 使用结果执行后的 SSE meta 事件近似结果集可用时刻；"
             "结果集本身仅在 final 返回，因此无法从现有接口精确观察。",
             "Agent 首字节以第一个 delta 事件近似；DONE 不代表一定成功，脚本另外验证 final 和降级状态。", "",
             "| 场景 | 问题 | 10 次 | 最小 | 中位 | P90 | 最大 | 目标 | 结果 | 首个 delta 中位 |",
             "| --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- | ---: |"]
    for scene, values, firsts, error in rows:
        name, question, _, _, _, goal = scene
        if error:
            measured = ', '.join(f'{v:.3f}' for v in values) or '—'
            lines.append(f"| {name} | {question} | {measured} | — | — | — | — | <{goal}s | 未完成：{error} | — |")
            continue
        p90 = sorted(values)[math.ceil(len(values) * .9) - 1]
        first = f"{statistics.median(firsts):.3f}" if firsts else "—"
        outcome = '达标' if p90 < goal else '未达标'
        if scene[2] == 'analyst':
            outcome = f'近似{outcome}（非正式结论）'
        lines.append(f"| {name} | {question} | {', '.join(f'{v:.3f}' for v in values)} | {min(values):.3f} | "
                     f"{statistics.median(values):.3f} | {p90:.3f} | {max(values):.3f} | <{goal}s | "
                     f"{outcome} | {first} |")
    lines.extend(["", "未达标时：以上端到端计时本身不能区分 LLM、检索与数据库耗时；"
                  "如无服务端分段数据，原因待进一步定位。", ""])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")


def main():
    rows = []
    with httpx.Client(base_url=BASE, timeout=180) as client:
        tokens = {name: login(client, name) for name in {s[3] for s in SCENES}}
        for scene in SCENES:
            values, firsts, error = [], [], None
            try:
                measure(client, scene, tokens[scene[3]])
                for _ in range(10):
                    elapsed, first = measure(client, scene, tokens[scene[3]])
                    values.append(elapsed)
                    if first is not None:
                        firsts.append(first)
            except Exception as exc:
                error = str(exc).replace("|", "/")
            rows.append((scene, values, firsts, error))
            render(rows)
            print(f"{scene[0]}: {'完成' if not error else error}", flush=True)


if __name__ == "__main__":
    main()
