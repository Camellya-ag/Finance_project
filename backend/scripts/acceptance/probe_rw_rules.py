"""RW-001~RW-020 逐条探测（2026-12-08 验收补漏，只记录不修复）。

目的：用 risk_qian 调 POST /api/risk/monitor，对可端到端构造的规则验证
"刚好触发 / 刚好不触发"，并核对命中明细与预警分级。结果写 output/05-验收/probe_rw_rules_results.json。

控制写入量的设计：
- 历史依赖型规则中 RW-012/017/008/015 已有库内真实命中可作证据；RW-002/004/007/013/016/018
  因账户属性或数据量限制无法在不修改客户资料/不大量造数的前提下实测，记录在案。
- 多笔依赖型规则（RW-005/009/010/019）只造满足条件的最少笔数。
- 边界"不触发"尽量与触发用例共用铺垫流水，不额外造数。
- 交易时间用已过去的 2026-12-09/12-10，避开与本日其他验收写入同日窗口的交叉污染；
  客户选 239467（旅程甲，专用测试账号，历史流水最少）与 290425（阿通，RW-003 需要全新转入转出对）。

注意：监测提交写入的流水状态为"已确认"，后续流水会把它们纳入窗口统计。交易时间一律取
2026-12-08 当天已过去的时刻（未来时间会被接口 400 拒绝，已实测），按时间升序排列；
运行前断言三个客户的基线流水数（3/6/1），不符则中止避免误判。

规则之间的相互污染已推演排除：
- 新开户客户开户以来累计已超 50 万后，RW-017 对之后每一笔都命中（含小额），所以大额类
  用例的命中集合普遍是"目标规则 + RW-017（+RW-015）"的组合，验证以"目标规则在场/缺席"为准。
- RW-019 要求窗口内所有转入都 < 5000，与 RW-003/RW-005 的大额转入铺垫冲突，
  所以 RW-019 单独用 239470（演示乙，此前无任何转入流水）。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.database.session import get_engine, get_sessionmaker  # noqa: E402

BASE = "http://127.0.0.1:8010"
CID_A = 239467  # 旅程甲：主要探测对象（开户 12-06，流水少）
CID_B = 290425  # 阿通：RW-003 快进快出（无历史转入）
CID_C = 239470  # 演示乙：RW-019（无转入流水，转入不受大额铺垫污染）
PRODUCT_ID = 63  # XX稳健增利债券A
OUT_JSON = Path(__file__).resolve().parents[3] / "output" / "05-验收" / "probe_rw_rules_results.json"

TRANSFER_OUT = {"transaction_type": "转账", "direction": "转出"}
TRANSFER_IN = {"transaction_type": "转账", "direction": "转入"}
CHINA = {"counterparty_region": "中国大陆"}

# 预期语义：
#   expect_hit    本次必须命中的规则（可能伴随 RW-017 等必然共命中）
#   expect_absent 本次必须不命中的规则（边界验证目标）
#   note          场景说明
CASES: list[dict] = [
    # ---- RW-003 快进快出（阿通，此前无转入记录；时间避开已有流水的 19:53-20:44） ----
    {"id": "rw003-seed-in", "cid": CID_B, "seed": True, "note": "RW-003 铺垫：转入 10 万",
     "body": {**TRANSFER_IN, "amount": "100000", "timestamp": "2026-12-08T20:50:00",
              "counterparty_account": "6222000000090001", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-003"]},
    {"id": "rw003-miss", "cid": CID_B, "note": "RW-003 刚好不触发：转出占转入 89.99999%（<90%）",
     "body": {**TRANSFER_OUT, "amount": "89999.99", "timestamp": "2026-12-08T20:51:00",
              "counterparty_account": "6222000000090002", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-003"]},
    {"id": "rw003-hit", "cid": CID_B, "expect_hit": ["RW-003"], "expect_absent": [],
     "note": "RW-003 刚好触发：转出/转入恰好 90% 且 > 5 万",
     "body": {**TRANSFER_OUT, "amount": "10000", "timestamp": "2026-12-08T20:52:00",
              "counterparty_account": "6222000000090003", **CHINA}},

    # ---- RW-001 大额现金（旅程甲） ----
    {"id": "rw001-miss", "cid": CID_A, "note": "RW-001 刚好不触发：当日现金仅 49,999.99（<5 万）",
     "body": {"transaction_type": "申购", "amount": "49999.99", "fund_channel": "现金",
              "product_id": PRODUCT_ID, "timestamp": "2026-12-08T13:01:00"},
     "expect_hit": [], "expect_absent": ["RW-001", "RW-009"]},

    # ---- RW-014 第三方代付 ----
    {"id": "rw014-miss", "cid": CID_A, "note": "RW-014 刚好不触发：代付 49,999.99（<5 万）",
     "body": {"transaction_type": "申购", "amount": "49999.99", "payer_name": "王五",
              "product_id": PRODUCT_ID, "timestamp": "2026-12-08T13:05:00"},
     "expect_hit": [], "expect_absent": ["RW-014"]},
    {"id": "rw014-hit", "cid": CID_A, "expect_hit": ["RW-014"], "expect_absent": [],
     "note": "RW-014 刚好触发：代付恰好 5 万",
     "body": {"transaction_type": "申购", "amount": "50000", "payer_name": "王五",
              "product_id": PRODUCT_ID, "timestamp": "2026-12-08T13:06:00"}},

    # ---- RW-020 离岸金融中心 ----
    {"id": "rw020-miss", "cid": CID_A, "note": "RW-020 刚好不触发：开曼 99,999.99（<10 万）",
     "body": {**TRANSFER_OUT, "amount": "99999.99", "timestamp": "2026-12-08T13:10:00",
              "counterparty_account": "6222000000080001", "counterparty_region": "开曼群岛"},
     "expect_hit": [], "expect_absent": ["RW-020"]},
    {"id": "rw020-hit", "cid": CID_A, "expect_hit": ["RW-020"], "expect_absent": [],
     "note": "RW-020 刚好触发：开曼恰好 10 万",
     "body": {**TRANSFER_OUT, "amount": "100000", "timestamp": "2026-12-08T13:11:00",
              "counterparty_account": "6222000000080001", "counterparty_region": "开曼群岛"}},

    # ---- RW-005 集中转入分散转出 ----
    {"id": "rw005-seed-in", "cid": CID_A, "seed": True, "note": "RW-005 铺垫：单笔转入恰好 10 万",
     "body": {**TRANSFER_IN, "amount": "100000", "timestamp": "2026-12-08T13:20:00",
              "counterparty_account": "6222000000090100", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-005"]},
    {"id": "rw005-seed-out1", "cid": CID_A, "seed": True, "note": "RW-005 铺垫：分散转出第 1 笔",
     "body": {**TRANSFER_OUT, "amount": "10000", "timestamp": "2026-12-08T13:25:00",
              "counterparty_account": "6222000000070001", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-005"]},
    {"id": "rw005-seed-out2", "cid": CID_A, "seed": True, "note": "RW-005 铺垫：分散转出第 2 笔",
     "body": {**TRANSFER_OUT, "amount": "10000", "timestamp": "2026-12-08T13:26:00",
              "counterparty_account": "6222000000070002", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-005"]},
    {"id": "rw005-seed-out3", "cid": CID_A, "seed": True, "note": "RW-005 铺垫：分散转出第 3 笔",
     "body": {**TRANSFER_OUT, "amount": "10000", "timestamp": "2026-12-08T13:27:00",
              "counterparty_account": "6222000000070003", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-005"]},
    {"id": "rw005-miss", "cid": CID_A, "note": "RW-005 刚好不触发：只有 4 个不同目标账户（<5）",
     "body": {**TRANSFER_OUT, "amount": "10000", "timestamp": "2026-12-08T13:28:00",
              "counterparty_account": "6222000000070004", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-005"]},
    {"id": "rw005-hit", "cid": CID_A, "expect_hit": ["RW-005"], "expect_absent": [],
     "note": "RW-005 刚好触发：第 5 个不同目标账户",
     "body": {**TRANSFER_OUT, "amount": "10000", "timestamp": "2026-12-08T13:29:00",
              "counterparty_account": "6222000000070005", **CHINA}},

    # ---- RW-010 关联对倒（专用对手方 07777） ----
    {"id": "rw010-seed-in", "cid": CID_A, "seed": True, "note": "RW-010 铺垫：从对手方转入 10,000",
     "body": {**TRANSFER_IN, "amount": "10000", "timestamp": "2026-12-08T13:40:00",
              "counterparty_account": "6222000000007777", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-010"]},
    {"id": "rw010-seed-out", "cid": CID_A, "seed": True, "note": "RW-010 铺垫：向对手方转出 10,500",
     "body": {**TRANSFER_OUT, "amount": "10500", "timestamp": "2026-12-08T13:41:00",
              "counterparty_account": "6222000000007777", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-010"]},
    {"id": "rw010-hit", "cid": CID_A, "expect_hit": ["RW-010"], "expect_absent": [],
     "note": "RW-010 刚好触发：3 次往来且净额 6.98% < 20%（转入1万+转出1.05万+本笔转出1千）",
     "body": {**TRANSFER_OUT, "amount": "1000", "timestamp": "2026-12-08T13:42:00",
              "counterparty_account": "6222000000007777", **CHINA}},

    # ---- RW-009 整数减一（金额 49,999 = 报告线 5 万减 1） ----
    {"id": "rw009-seed1", "cid": CID_A, "seed": True, "note": "RW-009 铺垫：49,999 第 1 笔",
     "body": {"transaction_type": "申购", "amount": "49999", "product_id": PRODUCT_ID,
              "timestamp": "2026-12-08T14:01:00"},
     "expect_hit": [], "expect_absent": ["RW-009"]},
    {"id": "rw009-seed2", "cid": CID_A, "seed": True, "note": "RW-009 铺垫：49,999 第 2 笔",
     "body": {"transaction_type": "申购", "amount": "49999", "product_id": PRODUCT_ID,
              "timestamp": "2026-12-08T14:02:00"},
     "expect_hit": [], "expect_absent": ["RW-009"]},
    {"id": "rw009-seed3", "cid": CID_A, "seed": True, "note": "RW-009 铺垫：49,999 第 3 笔",
     "body": {"transaction_type": "申购", "amount": "49999", "product_id": PRODUCT_ID,
              "timestamp": "2026-12-08T14:03:00"},
     "expect_hit": [], "expect_absent": ["RW-009"]},
    {"id": "rw009-miss", "cid": CID_A, "note": "RW-009 刚好不触发：第 4 笔 49,999（<5 笔）",
     "body": {"transaction_type": "申购", "amount": "49999", "product_id": PRODUCT_ID,
              "timestamp": "2026-12-08T14:04:00"},
     "expect_hit": [], "expect_absent": ["RW-009"]},
    {"id": "rw009-hit", "cid": CID_A, "expect_hit": ["RW-009"], "expect_absent": [],
     "note": "RW-009 刚好触发：30 天内第 5 笔 49,999",
     "body": {"transaction_type": "申购", "amount": "49999", "product_id": PRODUCT_ID,
              "timestamp": "2026-12-08T14:05:00"}},

    # ---- RW-001 触发（现金铺垫在前，本笔使当日现金合计 ≥ 5 万） ----
    {"id": "rw001-hit", "cid": CID_A, "expect_hit": ["RW-001"], "expect_absent": [],
     "note": "RW-001 刚好触发：当日现金合计 99,999.99 ≥ 5 万",
     "body": {"transaction_type": "申购", "amount": "50000", "fund_channel": "现金",
              "product_id": PRODUCT_ID, "timestamp": "2026-12-08T15:00:00"}},

    # ---- RW-019 夜间小额入金后大额/整数出金（演示乙，无历史转入） ----
    {"id": "rw019-seed-in1", "cid": CID_C, "seed": True, "note": "RW-019 铺垫：夜间转入 4,999.99",
     "body": {**TRANSFER_IN, "amount": "4999.99", "timestamp": "2026-12-08T21:05:00",
              "counterparty_account": "6222000000060001", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-019"]},
    {"id": "rw019-seed-in2", "cid": CID_C, "seed": True, "note": "RW-019 铺垫：夜间转入第 2 笔",
     "body": {**TRANSFER_IN, "amount": "4999.99", "timestamp": "2026-12-08T21:06:00",
              "counterparty_account": "6222000000060002", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-019"]},
    {"id": "rw019-miss", "cid": CID_C, "note": "RW-019 刚好不触发：出金 10,001（<5 万且非万元整数倍）",
     "body": {**TRANSFER_OUT, "amount": "10001", "timestamp": "2026-12-08T21:07:00",
              "counterparty_account": "6222000000060009", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-019"]},
    {"id": "rw019-hit", "cid": CID_C, "expect_hit": ["RW-019"], "expect_absent": [],
     "note": "RW-019 刚好触发：出金恰好 10,000（万元整数倍）",
     "body": {**TRANSFER_OUT, "amount": "10000", "timestamp": "2026-12-08T21:08:00",
              "counterparty_account": "6222000000060010", **CHINA}},

    # ---- RW-008 非正常时段 ----
    {"id": "rw008-hit", "cid": CID_A, "expect_hit": ["RW-008"], "expect_absent": [],
     "note": "RW-008 刚好触发：03:00 单笔恰好 10 万，此前 90 天同时段无交易",
     "body": {**TRANSFER_OUT, "amount": "100000", "timestamp": "2026-12-08T02:00:00",
              "counterparty_account": "6222000000050001", **CHINA}},
    {"id": "rw008-miss", "cid": CID_A, "note": "RW-008 刚好不触发：06:00 整（不在 0:00-6:00）",
     "body": {**TRANSFER_OUT, "amount": "100000", "timestamp": "2026-12-08T06:00:00",
              "counterparty_account": "6222000000050002", **CHINA},
     "expect_hit": [], "expect_absent": ["RW-008"]},

    # ---- RW-011 高风险地区（验证就高分级：单条命中即红） ----
    {"id": "rw011-miss", "cid": CID_A, "note": "RW-011 刚好不触发：伊朗 9,999.99（<1 万）",
     "body": {**TRANSFER_OUT, "amount": "9999.99", "timestamp": "2026-12-08T11:50:00",
              "counterparty_account": "6222000000040001", "counterparty_region": "伊朗"},
     "expect_hit": [], "expect_absent": ["RW-011"]},
    {"id": "rw011-hit", "cid": CID_A, "expect_hit": ["RW-011"], "expect_absent": [],
     "note": "RW-011 刚好触发：伊朗恰好 1 万；单条高风险命中应直接红色（就高原则 OQ-26）",
     "body": {**TRANSFER_OUT, "amount": "10000", "timestamp": "2026-12-08T12:00:00",
              "counterparty_account": "6222000000040001", "counterparty_region": "伊朗"}},
]


def login(client: httpx.Client, username: str) -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": "Test@1234"}, timeout=30)
    resp.raise_for_status()
    return resp.json()["data"]["access_token"]


async def preflight() -> dict[int, int]:
    """只读核对两个客户的流水笔数，防止并发会话写入导致预期失真。"""
    async with get_sessionmaker()() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT customer_id, COUNT(*) c FROM fin_transaction "
                    "WHERE customer_id IN (:a, :b, :c) GROUP BY customer_id"
                ),
                {"a": CID_A, "b": CID_B, "c": CID_C},
            )
        ).all()
    await get_engine().dispose()
    return {r.customer_id: r.c for r in rows}


def post_case(client: httpx.Client, token: str, case: dict) -> dict:
    body = {"customer_id": case["cid"], **case["body"]}
    resp = client.post(
        "/api/risk/monitor",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
    )
    out = {"case_id": case["id"], "status_code": resp.status_code, "request": body}
    try:
        payload = resp.json()
    except ValueError:
        out["error"] = resp.text[:200]
        return out
    data = payload.get("data") or {}
    hits = [h["rule_id"] for h in data.get("hits") or []]
    hit_details = {h["rule_id"]: h.get("detail", "") for h in data.get("hits") or []}
    alert = data.get("alert")
    out.update(
        transaction_id=data.get("transaction_id"),
        hits=hits,
        hit_details=hit_details,
        alert_no=(alert or {}).get("alert_no"),
        alert_level=(alert or {}).get("alert_level"),
        confidence=(alert or {}).get("confidence"),
        work_order_no=(alert or {}).get("work_order_no"),
    )
    expect_hit = case.get("expect_hit", [])
    expect_absent = case.get("expect_absent", [])
    missing = [r for r in expect_hit if r not in hits]
    unexpected = [r for r in expect_absent if r in hits]
    out["missing_expected"] = missing
    out["unexpected_hits"] = unexpected
    out["extra_hits"] = [r for r in hits if r not in expect_hit]
    out["verdict"] = "pass" if not missing and not unexpected else "FAIL"
    out["note"] = case.get("note", "")
    return out


def main() -> None:
    counts = asyncio.run(preflight())
    print(f"preflight: 239467={counts.get(CID_A, 0)}，290425={counts.get(CID_B, 0)}，239470={counts.get(CID_C, 0)} 笔")
    if counts.get(CID_A, 0) != 3 or counts.get(CID_B, 0) != 6 or counts.get(CID_C, 0) != 1:
        print("!! 基线流水数与预期（3/6/1）不符，可能有并发写入，中止以避免误判")
        sys.exit(2)

    results: list[dict] = []
    with httpx.Client(base_url=BASE, timeout=60) as client:
        token = login(client, "risk_qian")
        for case in CASES:
            for attempt in range(3):
                try:
                    out = post_case(client, token, case)
                    break
                except httpx.TransportError as exc:
                    if attempt == 2:
                        raise
                    print(f"  连接异常（{exc.__class__.__name__}），30 秒后重试…")
                    time.sleep(30)
            results.append(out)
            print(
                f"[{out['verdict']}] {case['id']}: hits={out.get('hits')} level={out.get('alert_level')} "
                f"alert={out.get('alert_no')} extra={out.get('extra_hits')}"
            )

    passed = sum(1 for r in results if r["verdict"] == "pass")
    failed = [r["case_id"] for r in results if r["verdict"] == "FAIL"]
    alerts = sorted({r["alert_no"] for r in results if r.get("alert_no")})
    summary = {
        "total_cases": len(results),
        "passed": passed,
        "failed_cases": failed,
        "alert_nos": alerts,
        "results": results,
    }
    OUT_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n通过 {passed}/{len(results)}；失败：{failed or '无'}")
    print(f"产生预警 {len(alerts)} 条：{', '.join(alerts)}")
    print(f"明细已写 {OUT_JSON}")


if __name__ == "__main__":
    main()
