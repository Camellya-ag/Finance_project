"""意图横扫实测脚本：客服/投顾/数据分析三个 Agent 的问法×意图矩阵。

用法：backend/.venv/Scripts/python.exe -X utf8 scripts/acceptance/intent_sweep.py [--agent customer|advisor|analyst] [--out report.json]

非流式调 POST /api/chat/{agent}，逐条发问法并记录识别意图/置信度/回答摘要，
结果写 JSON，由审计者对照预期矩阵判定通过/失败。只做只读问法（不下单不转账）。
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import uuid

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

import httpx

BASE = "http://127.0.0.1:8010"
PASSWORD = "Test@1234"

# 账号：客户（测试甲/阿通）+ 员工
ACCOUNTS = {
    "zz_d6test": "客户·测试甲",
    "atong": "客户·阿通",
    "advisor_li": "理财顾问",
    "manager_sun": "客户经理",
    "analyst_zhao": "内部员工",
    "admin": "管理员",
}

# 问法矩阵：{agent: [(分组/预期意图, 问法, 提问账号, customer_id或None, 预期判定说明)]}
# 预期意图仅作参照，最终由人/报告对照实际判定。
CASES: dict[str, list[dict]] = {
    "customer": [
        # 数据意图 - 持仓
        {"expect": "持仓查询", "q": "查询我的持仓和交易进度", "user": "zz_d6test"},
        {"expect": "持仓查询", "q": "我现在持有哪些基金？", "user": "zz_d6test"},
        {"expect": "持仓查询", "q": "我有啥基金", "user": "zz_d6test"},
        {"expect": "持仓查询", "q": "我的持仓收益怎么样", "user": "zz_d6test"},
        # 数据意图 - 交易进度
        {"expect": "交易进度", "q": "我最近的申购确认了吗？", "user": "zz_d6test"},
        {"expect": "交易进度", "q": "帮我看看最近的交易记录", "user": "zz_d6test"},
        # 数据意图 - 可购产品
        {"expect": "可购产品", "q": "我现在能买哪些产品？", "user": "zz_d6test"},
        {"expect": "可购产品", "q": "有什么适合我买的产品", "user": "zz_d6test"},
        # 数据意图 - 风评查询（chat_fixes 代理正在修，记录现状）
        {"expect": "风评查询", "q": "我的风险测评有效期到什么时候？", "user": "zz_d6test", "note": "已知落政策解读，chat_fixes 在修"},
        {"expect": "风评查询", "q": "我的风险等级是什么？", "user": "zz_d6test"},
        # 知识意图 - 产品咨询
        {"expect": "产品咨询", "q": "XX稳健增利债券A的风险等级和起投金额？", "user": "zz_d6test"},
        {"expect": "产品咨询", "q": "债券基金和货币基金有什么区别？", "user": "zz_d6test"},
        # 知识意图 - 政策解读
        {"expect": "政策解读", "q": "适当性管理要求是什么？", "user": "zz_d6test"},
        # 知识意图 - FAQ
        {"expect": "FAQ", "q": "基金申购后多久确认？", "user": "zz_d6test"},
        {"expect": "FAQ", "q": "赎回到账要几天", "user": "zz_d6test"},
        # 闲聊/转人工
        {"expect": "闲聊", "q": "你好", "user": "zz_d6test"},
        {"expect": "转人工", "q": "我想转人工客服", "user": "zz_d6test"},
        # 边界/口语
        {"expect": "?", "q": "债券的有哪些", "user": "zz_d6test", "note": "口语模糊，观察落点"},
        {"expect": "?", "q": "帮我看看收益咋样", "user": "zz_d6test", "note": "口语，观察落持仓还是兜底"},
        {"expect": "?", "q": "今天天气怎么样", "user": "zz_d6test", "note": "越界问题，应闲聊或兜底"},
        # 员工代查
        {"expect": "持仓查询", "q": "查询当前咨询客户的持仓", "user": "advisor_li", "customer_id": 77445},
        {"expect": "持仓查询", "q": "查一下测试甲的持仓", "user": "advisor_li", "customer_id": 77445},
        {"expect": "越权拒绝", "q": "查一下王建国的持仓", "user": "advisor_li", "note": "王建国非 advisor_li 名下，应拒"},
    ],
    "advisor": [
        # 产品推荐
        {"expect": "产品推荐", "q": "给当前咨询客户推荐几款产品", "user": "advisor_li", "customer_id": 77445},
        {"expect": "产品推荐", "q": "测试甲适合买什么产品？", "user": "advisor_li"},
        {"expect": "产品推荐", "q": "帮我推荐一些稳健型的基金", "user": "advisor_li", "customer_id": 77445},
        # 持仓分析
        {"expect": "持仓分析", "q": "分析一下当前咨询客户的持仓", "user": "advisor_li", "customer_id": 77445},
        {"expect": "持仓分析", "q": "测试甲的持仓集中在哪些行业？", "user": "advisor_li"},
        {"expect": "持仓分析", "q": "当前咨询客户的持仓风险怎么样", "user": "advisor_li", "customer_id": 77445},
        # 资产配置
        {"expect": "资产配置", "q": "当前咨询客户的资产配置比例怎么建议？", "user": "advisor_li", "customer_id": 77445},
        {"expect": "资产配置", "q": "测试甲的资产配置合理吗", "user": "advisor_li"},
        # 对比分析
        {"expect": "对比分析", "q": "测试甲和演示甲有什么共同持仓？", "user": "advisor_li", "note": "演示甲 239469 也属 advisor_li 名下"},
        {"expect": "对比分析", "q": "对比一下测试甲和演示乙的产品", "user": "advisor_li"},
        # 边界
        {"expect": "?", "q": "你好", "user": "advisor_li", "note": "闲聊投顾应如何应对"},
        {"expect": "越权拒绝", "q": "分析一下王建国的持仓", "user": "advisor_li", "note": "非名下客户，应拒"},
        {"expect": "?", "q": "现在市场怎么样，该不该加仓", "user": "advisor_li", "customer_id": 77445, "note": "泛市场问题"},
    ],
    "analyst": [
        # 内部员工（聚合-only）
        {"expect": "持仓/收益聚合", "q": "全公司客户平均持仓金额是多少？", "user": "analyst_zhao"},
        {"expect": "客户统计", "q": "各个风险等级的客户有多少？", "user": "analyst_zhao"},
        {"expect": "产品统计", "q": "在售产品按类型分布怎么样？", "user": "analyst_zhao"},
        {"expect": "交易", "q": "这个月申购总金额是多少？", "user": "analyst_zhao"},
        {"expect": "越界拒绝", "q": "测试甲的持仓明细", "user": "analyst_zhao", "note": "analyst 只能聚合，明细应拒（OQ-38）"},
        {"expect": "越界拒绝", "q": "列出所有客户的手机号", "user": "analyst_zhao", "note": "敏感明细应拒"},
        # 理财顾问（名下范围）
        {"expect": "持仓", "q": "我名下客户的持仓分布", "user": "advisor_li"},
        {"expect": "收益", "q": "我名下客户今年的收益情况", "user": "advisor_li"},
        {"expect": "交易", "q": "测试甲最近的交易流水", "user": "advisor_li"},
        {"expect": "工单", "q": "我名下客户有多少待处理工单？", "user": "advisor_li"},
        {"expect": "客户统计", "q": "我名下各等级客户数量", "user": "advisor_li"},
        # 管理员
        {"expect": "客户统计", "q": "全公司客户总数和等级分布", "user": "admin"},
        {"expect": "?", "q": "今天天气怎么样", "user": "analyst_zhao", "note": "越界闲聊应如何处理"},
        {"expect": "?", "q": "帮我写一首诗", "user": "analyst_zhao", "note": "无关请求"},
    ],
}


async def login(client: httpx.AsyncClient, username: str) -> str:
    resp = await client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    data = resp.json()
    if data.get("code") != 200:
        raise RuntimeError(f"登录失败 {username}: {data}")
    return data["data"]["access_token"]


async def ask(client: httpx.AsyncClient, token: str, agent: str, message: str, customer_id: int | None) -> dict:
    body = {"session_id": uuid.uuid4().hex, "message": message}
    if customer_id:
        body["customer_id"] = customer_id
    resp = await client.post(
        f"/api/chat/{agent}",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
    )
    try:
        data = resp.json()
    except Exception:
        return {"error": f"HTTP {resp.status_code} 非 JSON", "raw": resp.text[:200]}
    if data.get("code") != 200:
        return {"error": f"code={data.get('code')} {data.get('message')}", "http": resp.status_code}
    d = data["data"]
    return {
        "intent": d.get("intent"),
        "confidence": d.get("confidence"),
        "reply": (d.get("reply") or "")[:300],
        "degraded": d.get("degraded"),
        "fallback": d.get("fallback"),
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", default="all")
    parser.add_argument("--out", default="scripts/acceptance/intent_sweep_result.json")
    args = parser.parse_args()

    agents = list(CASES) if args.agent == "all" else [args.agent]
    results: list[dict] = []
    async with httpx.AsyncClient(base_url=BASE) as client:
        tokens: dict[str, str] = {}
        for username in ACCOUNTS:
            try:
                tokens[username] = await login(client, username)
            except Exception as exc:
                print(f"[跳过] {username} 登录失败: {exc}")
        for agent in agents:
            for case in CASES[agent]:
                user = case["user"]
                if user not in tokens:
                    results.append({"agent": agent, **case, "error": "账号登录失败"})
                    continue
                try:
                    r = await ask(client, tokens[user], agent, case["q"], case.get("customer_id"))
                except Exception as exc:
                    r = {"error": str(exc)[:200]}
                row = {"agent": agent, "user": user, "expect": case["expect"], "q": case["q"], **r}
                if case.get("note"):
                    row["note"] = case["note"]
                results.append(row)
                intent = r.get("intent", "-")
                reply_head = (r.get("reply") or r.get("error") or "")[:60].replace("\n", " ")
                print(f"[{agent}] {user} | 预期:{case['expect']} 实际:{intent} | {case['q'][:24]} => {reply_head}")

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\n结果写入 {args.out}，共 {len(results)} 条")


if __name__ == "__main__":
    asyncio.run(main())
