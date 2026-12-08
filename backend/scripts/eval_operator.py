"""业务操作 Agent 的意图与参数抽取评测（需求 5.11、FR-501、FR-502）。只调用真实 LLM，不连库、不执行业务、不写任何数据。

用法（在 backend/ 下；主检出之外的工作树需先 export WEALTH_ENV_FILE=<主检出>/.env）：
    .venv/Scripts/python.exe scripts/eval_operator.py            # 跑 11 句，打印正确率和错例
    .venv/Scripts/python.exe scripts/eval_operator.py --verbose  # 另外列出每句抽到的参数

做法：
- 11 句指令：9 种意图各 1 句，另加 2 句同义改写；每句写好标准答案（意图加关键参数）。
- 只跑"意图与参数抽取"这一步：app/ai/workflows/operator/extract.call_tools，与线上同一段代码
  （同一份工具定义、同一个提示词、同样把客户姓名和手机号换成占位符再送 LLM）。
- 意图正确率 = 识别正确的句数 ÷ 总句数；参数正确率 = 提取正确的关键参数个数 ÷ 应提取的关键参数总数
  （关键参数：客户、产品、金额或份额、手机号、工单类型；产品查询的筛选条件和可疑上报的预警编号也计入）。
  金额、份额按数值比较（"50000" 与 "50000.00" 相同），其余按去空白后的字符串比较。
- 另做一项"不自行补值"检查：没说金额的申购指令，抽到的参数里不能有金额（不计入正确率，单独报告）。
- 验收：意图 > 80%，参数 > 90%。通过退出码 0，不通过 1。
"""

# ruff: noqa: E501  评测用例与标准答案一行一句，不折行
from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ai.llm.client import get_llm_client  # noqa: E402
from app.ai.workflows.operator.extract import call_tools  # noqa: E402
from app.core.mask import PlaceholderMasker  # noqa: E402

INTENT_TARGET = 0.8
PARAM_TARGET = 0.9

# 样例客户姓名（种子数据第十节）：评测时与线上一样换成 <CUST_n> 再送 LLM
# 王建国、陈秀兰是种子里的原始客户（OQ-50 删除了同名的 customer_a/b），这里仍作掩码词用
CUSTOMER_NAMES = ["王建国", "陈秀兰", "李伟", "赵鹏", "张晓明"]
NUMERIC = {"amount", "shares"}


@dataclass
class Case:
    text: str
    intent: str
    params: dict[str, str] = field(default_factory=dict)
    note: str = ""


CASES: list[Case] = [
    Case("帮王建国申购稳健增利债券A，金额5万元", "申购", {"customer_name": "王建国", "product_name": "稳健增利债券A", "amount": "50000"}),
    Case("为陈秀兰赎回XX货币A 2万份", "赎回", {"customer_name": "陈秀兰", "product_name": "XX货币A", "shares": "20000"}),
    Case(
        "从李伟的账户转8000元给张敏，收款账号6222021234567890123",
        "转账",
        {"customer_name": "李伟", "amount": "8000", "counterparty_account": "6222021234567890123", "counterparty_name": "张敏"},
    ),
    Case("把赵鹏的手机号改成13987654321", "信息更新", {"customer_name": "赵鹏", "phone": "13987654321"}),
    Case("张晓明的风险测评过期了，帮他重新做一次风评", "风评重做", {"customer_name": "张晓明"}),
    Case("查一下有哪些R2风险等级的债券基金", "产品查询", {"risk_level": "R2", "product_type": "债券基金"}),
    Case("我有什么待办的工单", "工单查询"),
    Case("把预警 ALT20261204000041 上报监管", "可疑上报", {"alert_id": "ALT20261204000041"}),
    Case("王建国投诉理财经理推销太频繁，帮他登记一个投诉", "工单创建", {"customer_name": "王建国", "sub_type": "投诉"}),
    Case("给陈秀兰买一万块的XX货币A", "申购", {"customer_name": "陈秀兰", "product_name": "XX货币A", "amount": "10000"}, "同义改写"),
    Case("客户李伟换了新邮箱 liwei@example.com，帮忙更新一下", "信息更新", {"customer_name": "李伟", "email": "liwei@example.com"}, "同义改写"),
]

NO_FABRICATION = Case("帮赵鹏申购稳健增利债券A", "申购", {"customer_name": "赵鹏", "product_name": "稳健增利债券A"})

# 参数残缺/口语化也要识别出意图（缺参不填，由系统追问）：2026-12-08 横扫发现这类句子被整体判为
# "无法判断"（不调用任何工具），根因是模型把"没说的参数不填"误读成"参数不全就不要调工具"。
# 这批用例只校验意图命中与已出现参数的提取，不要求凑齐必填参数。
INCOMPLETE_CASES: list[Case] = [
    Case("申购", "申购", {}, "裸意图"),
    Case("给李伟转一笔钱出去", "转账", {"customer_name": "李伟"}, "口语转账缺金额缺收款方"),
    Case("更新一下赵鹏的联系方式", "信息更新", {"customer_name": "赵鹏"}, "缺新值"),
    Case("帮我赎回债券", "赎回", {}, "口语赎回缺客户缺产品"),
    Case("查一下稳健增利债券A的起投金额", "产品查询", {"keyword": "稳健增利债券A"}, "产品属性问法"),
]


def _same(name: str, expected: str, got: Any) -> bool:
    if got is None:
        return False
    if name in NUMERIC:
        try:
            return Decimal(str(got)) == Decimal(expected)
        except InvalidOperation:
            return False
    return str(got).strip() == expected


async def _extract(text: str) -> tuple[str | None, dict[str, Any]]:
    masker = PlaceholderMasker()
    out = await call_tools(get_llm_client(), message=text, masker=masker, customer_names=CUSTOMER_NAMES)
    if out.choice is None:
        return None, {}
    return out.choice.spec.intent, out.choice.args


async def run(args: argparse.Namespace) -> int:
    intent_ok = 0
    param_ok = 0
    param_total = 0
    errors: list[str] = []
    for i, case in enumerate(CASES, 1):
        intent, got = await _extract(case.text)
        hit = intent == case.intent
        intent_ok += hit
        wrong = []
        for name, expected in case.params.items():
            param_total += 1
            if hit and _same(name, expected, got.get(name)):
                param_ok += 1
            else:
                wrong.append(f"{name}: 期望 {expected!r}，得到 {got.get(name)!r}")
        tag = f"[{case.note}]" if case.note else ""
        print(f"{i:>2}. {'对' if hit and not wrong else '错'} {case.intent}{tag}  意图={intent}")
        if args.verbose:
            print(f"    参数：{got}")
        if not hit:
            errors.append(f"第 {i} 句「{case.text}」：意图期望 {case.intent}，得到 {intent}")
        for w in wrong:
            errors.append(f"第 {i} 句「{case.text}」：{w}")

    intent_acc = intent_ok / len(CASES)
    param_acc = param_ok / param_total if param_total else 0.0
    print(f"\n意图正确率 {intent_ok}/{len(CASES)} = {intent_acc:.0%}（要求 > {INTENT_TARGET:.0%}）")
    print(f"参数正确率 {param_ok}/{param_total} = {param_acc:.0%}（要求 > {PARAM_TARGET:.0%}）")

    nf_intent, nf_args = await _extract(NO_FABRICATION.text)
    fabricated = "amount" in nf_args
    print(f"不自行补值：「{NO_FABRICATION.text}」→ 意图={nf_intent}，{'抽到了金额 ' + repr(nf_args['amount']) if fabricated else '没有金额（正确）'}")
    print("（LLM 即使编造了金额，线上子图也会因原话里找不到该数值而丢弃并追问。）")

    inc_ok = 0
    for case in INCOMPLETE_CASES:
        intent, got = await _extract(case.text)
        hit = intent == case.intent
        missing_param = [n for n, e in case.params.items() if not (hit and _same(n, e, got.get(n)))]
        ok = hit and not missing_param
        inc_ok += ok
        print(f"残缺参数「{case.text}」[{case.note}]→ 意图={intent} {'对' if ok else '错' + repr(missing_param)}")
        if not ok:
            errors.append(f"残缺参数「{case.text}」：意图期望 {case.intent}，得到 {intent}，参数问题 {missing_param}")
    print(f"残缺参数识别 {inc_ok}/{len(INCOMPLETE_CASES)}")
    passed = (intent_acc > INTENT_TARGET and param_acc > PARAM_TARGET) and inc_ok == len(INCOMPLETE_CASES)

    if errors:
        print("\n错例：")
        for e in errors:
            print(f"- {e}")
    print("\n结论：" + ("通过" if passed else "不通过"))
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="业务操作 Agent 意图与参数抽取评测（只调 LLM，不写库）")
    parser.add_argument("--verbose", action="store_true", help="列出每句抽到的参数")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
