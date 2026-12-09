"""不连库的单元测试：工具定义与接口请求模型的参数名一致、金额规范化、"确认"与候选选择的识别、幂等键、图的结构。"""

# ruff: noqa: E501  测试里的长断言行不折行，保持可读
from __future__ import annotations

import inspect

import pytest

from app.ai.agents.operator import OperatorAgent
from app.ai.workflows.operator import build_operator_graph
from app.ai.workflows.operator.extract import is_cancel_text, is_confirm_text, pick_candidate, restore_placeholders
from app.ai.workflows.operator.nodes import idempotency_key
from app.ai.workflows.operator.tools import (
    INTENT_SPECS,
    SPEC_BY_TOOL,
    TOOL_SCHEMAS,
    normalize_number,
    number_in_text,
    sanitize_args,
)
from app.api import product as product_api
from app.api.operation.contact import ContactIn
from app.api.operation.purchase import PurchaseIn
from app.api.operation.redeem import RedeemIn
from app.api.operation.transfer import TransferIn
from app.api.workorder import WorkOrderCreateIn
from app.core.mask import PlaceholderMasker

# LLM 只知道名字：customer_id、product_id 换成 customer_name、product_name，工单的 biz_content 由 description 拼成
_RENAMED = {"customer_name": "customer_id", "product_name": "product_id", "description": "biz_content"}


def _fields_of(tool: str) -> set[str]:
    return {_RENAMED.get(k, k) for k in SPEC_BY_TOOL[tool].properties}


@pytest.mark.parametrize(
    "tool,model",
    [("purchase", PurchaseIn), ("redeem", RedeemIn), ("transfer", TransferIn), ("update_contact", ContactIn)],
)
def test_order_tool_params_match_request_models(tool, model):
    assert _fields_of(tool) == set(model.model_fields) - {"user_id"}


def test_workorder_and_product_tool_params_match_api():
    assert _fields_of("create_workorder") <= set(WorkOrderCreateIn.model_fields)
    assert _fields_of("reassess_risk") <= set(WorkOrderCreateIn.model_fields)
    assert _fields_of("query_product") <= set(inspect.signature(product_api.list_products).parameters)


def test_twelve_tools_each_with_one_intent():
    assert len(INTENT_SPECS) == 12 and len(TOOL_SCHEMAS) == 12
    assert {s.intent for s in INTENT_SPECS} == {"申购", "赎回", "转账", "信息更新", "风评重做", "产品查询", "可疑上报", "工单创建", "工单查询", "持仓查询", "交易查询", "客户查询"}
    assert all(t["function"]["parameters"]["required"] == [] for t in TOOL_SCHEMAS)  # 缺参由服务端追问


def test_capabilities_cover_exactly_the_intent_permissions():
    assert OperatorAgent.capabilities == {"chat.operator", *(s.permission for s in INTENT_SPECS)}


@pytest.mark.parametrize(
    "raw,expected",
    [("5万", "50000"), ("1.5万元", "15000"), ("50,000", "50000"), ("20000 份", "20000"), (10000, "10000"), ("10000.01", "10000.01"), (12.5, "12.5")],
)
def test_normalize_number(raw, expected):
    assert normalize_number(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "五万", "很多", "-100", "0", True, "5万块钱吧"])
def test_normalize_number_rejects(raw):
    assert normalize_number(raw) is None


@pytest.mark.parametrize(
    "value,text",
    [("50000", "申购5万"), ("50000", "申购五万元"), ("25000", "两万五千块"), ("10500", "一万零五百"), ("15000", "1.5万"), ("50000", "50,000元"), ("20000", "赎回2万份"), ("3.5", "三点五")],
)
def test_number_in_text_found(value, text):
    assert number_in_text(value, text)


@pytest.mark.parametrize(
    "value,text",
    [("10000", "帮张三申购测试稳健OP1a2b3c"), ("50000", "申购5千"), ("10000", "查一下产品"), ("2000", "手机号13812341000")],
)
def test_number_in_text_not_found(value, text):
    assert not number_in_text(value, text)


def test_sanitize_args_keeps_only_defined_fields_and_valid_enums():
    spec = SPEC_BY_TOOL["create_workorder"]
    out = sanitize_args(spec, {"customer_name": " 张三 ", "sub_type": "表扬", "priority": "特急", "evil": "x", "description": ""})
    assert out == {"customer_name": "张三", "priority": "特急"}
    assert sanitize_args(SPEC_BY_TOOL["purchase"], {"amount": "很多"}) == {}


@pytest.mark.parametrize("text", ["确认", "确定", "确认。", "我确认", "确认办理", "确认无误！"])
def test_confirm_text(text):
    assert is_confirm_text(text)


@pytest.mark.parametrize("text", ["确认一下张三的手机号", "不确认", "先别确认", "", "好的"])
def test_not_confirm_text(text):
    assert not is_confirm_text(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("取消", True), ("取消吧", True), ("不办了", True), ("算了", True), ("撤销这笔", True), ("我取消", True),
     ("取消张三的申购，改成赎回", False), ("确认", False), ("", False)],
)
def test_cancel_text(text, expected):
    assert is_cancel_text(text) is expected


def test_pick_candidate():
    customers = [{"index": 1, "customer_id": 11, "phone_tail": "1111"}, {"index": 2, "customer_id": 22, "phone_tail": "2222"}]
    assert pick_candidate("尾号2222", customers, "customer")["customer_id"] == 22
    assert pick_candidate("第一个", customers, "customer")["customer_id"] == 11
    assert pick_candidate("2", customers, "customer")["customer_id"] == 22
    assert pick_candidate("尾号3333", customers, "customer") is None
    assert pick_candidate("帮王建国申购2222元的那个稳健增利债券A产品吧", customers, "customer") is None  # 太长：交给 LLM
    products = [{"index": 1, "product_id": 5, "product_code": "F001", "product_name": "稳健A"}, {"index": 2, "product_id": 6, "product_code": "F002", "product_name": "稳健C"}]
    assert pick_candidate("f002", products, "product")["product_id"] == 6
    assert pick_candidate("稳健A", products, "product")["product_id"] == 5
    assert pick_candidate("第二款", products, "product")["product_id"] == 6


def test_restore_placeholders_accepts_variants_seen_from_real_llm():
    m = PlaceholderMasker()
    masked = m.mask("帮王建国改手机13987654321，卡号6222021234567890123", ["王建国"])
    assert "王建国" not in masked
    for written in ("<CUST_1>", "CUST_1", "＜CUST_1＞"):
        assert restore_placeholders(m, written) == "王建国"
    assert restore_placeholders(m, "PHONE_1 尾号4321") == "13987654321"
    assert restore_placeholders(m, "CARD_1") == "6222021234567890123"
    assert restore_placeholders(m, "王建国") == "王建国"  # 已还原的值不变
    assert restore_placeholders(m, "CUST_9") == "<CUST_9>"  # 不认识的编号不还原成任何人
    assert sanitize_args(SPEC_BY_TOOL["purchase"], {"customer_name": '"陈秀兰"'}) == {"customer_name": "陈秀兰"}


def test_idempotency_key_is_bounded_and_distinct():
    assert idempotency_key("abc", 3) == "op:abc:3"
    long_sid = "x" * 64
    k = idempotency_key(long_sid, 12)
    assert len(k) <= 64 and k.endswith(":12") and k != idempotency_key(long_sid, 13)


def test_graph_compiles_with_expected_nodes():
    g = build_operator_graph()
    assert {"extract", "authorize", "resolve_customer", "resolve_product", "check_params", "execute", "confirm", "await_confirm", "finish"} <= set(g.nodes)
    OperatorAgent.compiled_graph()  # 能挂到骨架上编译
