# ruff: noqa: E501
"""Agent 常见问题全量实问验收执行器（2026-12-09）。

对照《Agent常见问题全量实问验收.html》的 80 道题，直连 127.0.0.1:8010 真实后端实问。
用例表在 faq_audit_cases.json：每题给出登录账号、agent_type、客户上下文、问题文本与判定口径
（must_any 组内任一命中、must_all 全部命中、forbidden 命中即失败；语义题由执行人复核标记）。

用法（在仓库根）：
  backend/.venv/Scripts/python.exe -X utf8 backend/scripts/acceptance/faq_audit_runner.py --batch a --out output/05-验收/faq-audit-20261209/results-a.json

注意：
- 只用专用测试客户（测试甲 77445、演示甲 239469、演示乙 239470），不用种子客户造业务数据。
- 产生工单/会话/归档的用例带 writes=True，跑完登记待清理清单。
- 该脚本只实问不清理；清理按验收流程另行执行。
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
import uuid
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import httpx  # noqa: E402

BASE = "http://127.0.0.1:8010"
PASSWORD = "Test@1234"
CASES_FILE = Path(__file__).resolve().parent / "faq_audit_cases.json"

_tokens: dict[str, str] = {}


def token(user: str) -> str:
    if user not in _tokens:
        resp = httpx.post(f"{BASE}/api/auth/login", json={"username": user, "password": PASSWORD}, timeout=15)
        resp.raise_for_status()
        _tokens[user] = resp.json()["data"]["access_token"]
    return _tokens[user]


def chat(user: str, agent_type: str, message: str, customer_id: int | None = None) -> dict:
    sid = uuid.uuid4().hex[:16]
    body: dict = {"agent_type": agent_type, "session_id": sid, "message": message, "stream": False}
    if customer_id:
        body["customer_id"] = customer_id
    resp = httpx.post(
        f"{BASE}/api/chat", json=body,
        headers={"Authorization": f"Bearer {token(user)}"}, timeout=180,
    )
    out: dict = {"session_id": sid, "http": resp.status_code}
    try:
        payload = resp.json()
    except Exception:
        out.update(error=resp.text[:300], reply="", intent="?")
        return out
    data = payload.get("data") or {}
    out["code"] = payload.get("code")
    if isinstance(data, dict) and "reply" in data:
        out.update(
            reply=data.get("reply") or "",
            intent=data.get("intent") or "?",
            confidence=data.get("confidence"),
            source_references=data.get("source_references") or [],
        )
    else:
        out.update(reply=payload.get("message") or "", intent="?", error=(payload.get("message") or "")[:300])
    return out


def judge(reply: str, criteria: dict) -> tuple[bool, list[str]]:
    """机械初判：返回 (pass, reasons)。语义存疑的由执行人复核。"""
    if not criteria:
        return True, []
    text = reply or ""
    reasons: list[str] = []
    ok = True
    for group in criteria.get("must_any_groups", []):
        if not any(k in text for k in group):
            ok = False
            reasons.append(f"缺少任一关键词：{'/'.join(group)}")
    for kw in criteria.get("must_all", []):
        if kw not in text:
            ok = False
            reasons.append(f"缺少关键词：{kw}")
    for kw in criteria.get("forbidden", []):
        if kw in text:
            ok = False
            reasons.append(f"命中禁止词：{kw}")
    return ok, reasons


def run(indices: list[int]) -> list[dict]:
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
    by_index = {c["index"]: c for c in cases}
    results = []
    for idx in indices:
        case = by_index[idx]
        started = time.time()
        try:
            data = chat(case["user"], case["agent_type"], case["message"], case.get("customer_id"))
        except Exception as exc:  # noqa: BLE001
            results.append({"index": idx, "error": str(exc), "pass": False, "verdict": "error"})
            print(f"[ERROR] #{idx} {case['message'][:30]} {exc}")
            continue
        elapsed_ms = int((time.time() - started) * 1000)
        reply = data.get("reply") or ""
        http_ok = data.get("http") == 200
        mech_ok, reasons = judge(reply, case.get("criteria", {}))
        passed = http_ok and mech_ok
        verdict = "pass" if passed else ("review" if http_ok else "fail")
        results.append({
            "index": idx,
            "agent_key": case["agent_key"],
            "category": case["category"],
            "question": case["message"],
            "hint": case.get("hint", ""),
            "user": case["user"],
            "agent_type": case["agent_type"],
            "customer_id": case.get("customer_id"),
            "http": data.get("http"),
            "intent": data.get("intent"),
            "confidence": data.get("confidence"),
            "elapsed_ms": elapsed_ms,
            "reply": reply,
            "sources": [s.get("source") or s.get("doc_code") or s.get("title") or "" for s in data.get("source_references", [])],
            "judge_reasons": reasons,
            "pass": passed,
            "verdict": verdict,
            "writes": case.get("writes", False),
            "session_id": data.get("session_id"),
        })
        status = verdict.upper()
        print(f"[{status}] #{idx} {case['agent_type']} intent={data.get('intent')} http={data.get('http')} ({elapsed_ms}ms) {reply[:80]!r} {';'.join(reasons)[:100]}")
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", default="", help="按批次名过滤（cases 里的 batch 字段），逗号分隔")
    parser.add_argument("--indices", default="", help="按题号过滤，逗号分隔，优先于 batch")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
    if args.indices:
        indices = [int(x) for x in args.indices.split(",") if x.strip()]
    elif args.batch:
        wanted = {b.strip() for b in args.batch.split(",") if b.strip()}
        indices = [c["index"] for c in cases if c["batch"] in wanted]
    else:
        indices = [c["index"] for c in cases]
    results = run(indices)
    passed = sum(1 for r in results if r.get("pass"))
    print(f"\n== 批次汇总 {passed}/{len(results)} 机械判定通过 ==")
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        print("已写入", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
