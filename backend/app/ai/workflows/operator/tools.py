"""9 种意图的工具定义（Function Calling）与参数规范化（FR-501、FR-502，API 第四节）。

每种意图一个工具，交给 chat_model().bind_tools() 让 LLM 选工具、填参数。参数名与对应接口的请求模型一致
（app/api/operation/ 的 PurchaseIn、RedeemIn、TransferIn、ContactIn，app/api/workorder.py 的 WorkOrderCreateIn，
GET /api/product/list 的查询参数），只有两处不同，因为 LLM 只知道名字、不知道编号：
- customer_id → customer_name：客户姓名，服务端在经办人可访问的范围内解析成 customer_id；
- product_id  → product_name：产品名称或代码，服务端模糊匹配成 product_id。
工单的 biz_content 由 description（问题描述）拼成 {"description": ..., "source": "业务操作对话"}。

LLM 给出的参数一律不直接执行：先经 sanitize_args 只留定义里的字段、规范化金额与份额，再由子图解析客户和产品，
最后交给 OrderService / 工单服务 / 产品服务；授权、适当性、二次确认、幂等都在服务里，这里不做任何判断。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_TEXT = 500  # 文本参数截断长度（工单描述、地址等）
_QUOTES = "\"'“”‘’「」『』"

# 产品查询没有单独的权限码：permissions.yaml 里产品列表归 chat.customer（全部角色），而 FR-503、API 第四节规定
# 业务操作里的"产品查询"归理财顾问。先借用只授予理财顾问的 order.purchase（产品查询是为申购选产品），
# 以后新增 product.query 权限码（只授予理财顾问）时替换这一处即可。
PRODUCT_QUERY_PERMISSION = "order.purchase"

PRIORITIES = ("普通", "紧急", "特急")
PRODUCT_TYPES = ("货币基金", "债券基金", "混合基金", "股票基金", "银行理财", "保险产品", "信托产品", "结构性存款")
RISK_LEVELS = ("R1", "R2", "R3", "R4", "R5")
PRODUCT_STATUSES = ("在售", "暂停", "到期", "清盘")
WORK_ORDER_STATUSES = ("待处理", "处理中", "待审核", "已完成", "已驳回")
WORK_ORDER_TYPE_LIST = ("产品申购", "产品赎回", "资金转账", "信息变更", "投诉建议", "风评重做", "可疑交易上报")

_CUSTOMER = {"type": "string", "description": "客户姓名；文本里是 <CUST_n> 这样的占位符时原样填写"}
_PRODUCT = {"type": "string", "description": "产品名称或产品代码，按用户原话填写，不要补全或改写"}


@dataclass(frozen=True)
class IntentSpec:
    intent: str  # 中文意图名（响应的 intent、归档的 intent）
    tool: str  # 工具名
    action: str  # 对应的业务接口（响应的 action 字段）
    permission: str  # 授权项，只用来调用 policy.authorize
    description: str  # 工具说明（给 LLM）
    properties: dict[str, dict[str, Any]]
    needs_customer: bool = True
    needs_product: bool = False
    verb: str = ""  # 追问产品时的动词：申购 / 赎回
    # 必填参数组：(参数名们, 追问)。一组里任意一个有值即满足，按顺序追问第一组缺的
    required: tuple[tuple[tuple[str, ...], str], ...] = ()
    numeric: tuple[str, ...] = ()  # 金额、份额：规范化成十进制字符串

    def tool_schema(self) -> dict[str, Any]:
        """OpenAI 格式的工具定义（bind_tools 原样接受）。不设 required：缺参由服务端追问，不让 LLM 硬填。"""
        return {
            "type": "function",
            "function": {
                "name": self.tool,
                "description": self.description,
                "parameters": {"type": "object", "properties": self.properties, "required": []},
            },
        }


INTENT_SPECS: tuple[IntentSpec, ...] = (
    IntentSpec(
        intent="申购",
        tool="purchase",
        action="POST /api/operation/purchase",
        permission="order.purchase",
        description="为客户申购（买入）理财产品或基金",
        properties={
            "customer_name": _CUSTOMER,
            "product_name": _PRODUCT,
            "amount": {"type": "string", "description": "申购金额（元），阿拉伯数字字符串，如 50000；用户没说就不填"},
        },
        needs_product=True,
        verb="申购",
        required=((("amount",), "请问申购金额是多少？"),),
        numeric=("amount",),
    ),
    IntentSpec(
        intent="赎回",
        tool="redeem",
        action="POST /api/operation/redeem",
        permission="order.redeem",
        description="为客户赎回（卖出）持有的产品份额",
        properties={
            "customer_name": _CUSTOMER,
            "product_name": _PRODUCT,
            "shares": {"type": "string", "description": "赎回份额（份），阿拉伯数字字符串，如 20000；用户没说就不填"},
        },
        needs_product=True,
        verb="赎回",
        required=((("shares",), "请问赎回多少份？"),),
        numeric=("shares",),
    ),
    IntentSpec(
        intent="转账",
        tool="transfer",
        action="POST /api/operation/transfer",
        permission="order.transfer",
        description="从客户账户向他人账户转出资金",
        properties={
            "customer_name": _CUSTOMER,
            "amount": {"type": "string", "description": "转账金额（元），阿拉伯数字字符串；用户没说就不填"},
            "counterparty_account": {"type": "string", "description": "收款方账号；是 <CARD_n> 占位符时原样填写"},
            "counterparty_name": {"type": "string", "description": "收款方户名"},
            "counterparty_region": {"type": "string", "description": "收款方所在地区，用户没说就不填"},
        },
        required=(
            (("amount",), "请问转账金额是多少？"),
            (("counterparty_account",), "请提供收款方账号。"),
            (("counterparty_name",), "请提供收款方户名。"),
        ),
        numeric=("amount",),
    ),
    IntentSpec(
        intent="信息更新",
        tool="update_contact",
        action="PUT /api/operation/contact",
        permission="order.contact",
        description="更新客户的联系信息：手机号、邮箱、地址",
        properties={
            "customer_name": _CUSTOMER,
            "phone": {"type": "string", "description": "新手机号；是 <PHONE_n 尾号xxxx> 占位符时原样填写"},
            "email": {"type": "string", "description": "新邮箱"},
            "address": {"type": "string", "description": "新地址"},
        },
        required=((("phone", "email", "address"), "请问要把客户的手机号、邮箱或地址更新成什么？"),),
    ),
    IntentSpec(
        intent="风评重做",
        tool="reassess_risk",
        action="POST /api/workorder",
        permission="workorder.create.reassess",
        description="为客户发起风险测评重做（生成风评重做工单，提示客户重新答题）",
        properties={
            "customer_name": _CUSTOMER,
            "priority": {"type": "string", "enum": list(PRIORITIES), "description": "优先级，用户没说就不填"},
            "description": {"type": "string", "description": "重做原因，用户没说就不填"},
        },
    ),
    IntentSpec(
        intent="产品查询",
        tool="query_product",
        action="GET /api/product/list",
        permission=PRODUCT_QUERY_PERMISSION,
        description="查询产品信息：按名称、代码、基金经理关键字，或按产品类型、风险等级、状态筛选",
        properties={
            "keyword": {"type": "string", "description": "产品名称、代码或基金经理关键字"},
            "product_type": {"type": "string", "enum": list(PRODUCT_TYPES)},
            "risk_level": {"type": "string", "enum": list(RISK_LEVELS)},
            "status": {"type": "string", "enum": list(PRODUCT_STATUSES)},
        },
        needs_customer=False,
    ),
    IntentSpec(
        intent="持仓查询",
        tool="query_holdings",
        action="查询客户持仓",
        permission="profile.view",
        description="查询指定客户当前持有的产品及持仓",
        properties={"customer_name": _CUSTOMER},
    ),
    IntentSpec(
        intent="交易查询",
        tool="query_transactions",
        action="查询客户交易",
        permission="transaction.view",
        description="查询指定客户最近的交易记录和交易状态",
        properties={"customer_name": _CUSTOMER},
    ),
    IntentSpec(
        intent="客户查询",
        tool="query_customer",
        action="GET /api/profile/{customer_id}",
        permission="profile.view",
        description="查询指定客户的基本资料、客户等级与风险等级",
        properties={"customer_name": _CUSTOMER},
    ),
    IntentSpec(
        intent="工单查询",
        tool="query_workorder",
        action="GET /api/workorder/list",
        permission="workorder.view",
        description="查询自己的待办工单或工单列表，可按状态、类型筛选；不涉及具体某位客户",
        properties={
            "status": {"type": "string", "enum": list(WORK_ORDER_STATUSES), "description": "工单状态，用户没说就不填"},
            "order_type": {
                "type": "string",
                "enum": list(WORK_ORDER_TYPE_LIST),
                "description": "工单类型，用户没说就不填",
            },
        },
        needs_customer=False,
    ),
    IntentSpec(
        intent="可疑上报",
        tool="report_suspicious",
        action="PUT /api/risk/alert/{alert_id}/handle",
        permission="alert.report",
        description="上报可疑交易：把一条已确认的风控预警做模拟报送（需预警编号）；"
        "或直接上报某位客户的可疑交易行为（需客户姓名和可疑原因），系统会生成待核查线索和上报工单",
        needs_customer=False,
        properties={
            "alert_id": {"type": "string", "description": "预警编号，如 ALT20261204000041，或预警的数字 ID"},
            "customer_name": _CUSTOMER,
            "reason": {"type": "string", "description": "可疑原因或情况说明，如资金来源不明、频繁大额转账"},
        },
        required=(
            (
                ("alert_id", "customer_name"),
                "请问要报送哪条已确认的预警（提供预警编号），还是上报哪位客户的可疑交易（提供客户姓名）？",
            ),
        ),
    ),
    IntentSpec(
        intent="工单创建",
        tool="create_workorder",
        action="POST /api/workorder",
        permission="workorder.create.complaint",
        description="为客户登记投诉或建议，创建投诉建议工单",
        properties={
            "customer_name": _CUSTOMER,
            "sub_type": {"type": "string", "enum": ["投诉", "建议"], "description": "投诉还是建议"},
            "priority": {"type": "string", "enum": list(PRIORITIES), "description": "优先级，用户没说就不填"},
            "description": {"type": "string", "description": "投诉或建议的内容"},
        },
        required=((("description",), "请简要描述投诉或建议的内容。"),),
    ),
)

SPEC_BY_INTENT: dict[str, IntentSpec] = {s.intent: s for s in INTENT_SPECS}
SPEC_BY_TOOL: dict[str, IntentSpec] = {s.tool: s for s in INTENT_SPECS}
TOOL_SCHEMAS: list[dict[str, Any]] = [s.tool_schema() for s in INTENT_SPECS]
INTENTS: tuple[str, ...] = tuple(s.intent for s in INTENT_SPECS)

# 工单类意图 → (order_type, 固定的 sub_type；None 表示取参数 sub_type)
WORK_ORDER_TYPES: dict[str, tuple[str, str | None]] = {"风评重做": ("风评重做", None), "工单创建": ("投诉建议", None)}


# ---------------------------------------------------------------------------
# 参数规范化
# ---------------------------------------------------------------------------
_UNITS = {"万": Decimal(10000), "千": Decimal(1000), "百": Decimal(100), "亿": Decimal(100000000)}
_NUMBER_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*(万|千|百|亿)?\s*(?:元|块|份|人民币)?$")


def normalize_number(value: Any) -> str | None:
    """金额、份额规范成十进制字符串（"5万" → "50000"，"1,000.50" → "1000.5"）。认不出返回 None，按缺参处理。

    不收浮点数：LLM 返回数字类型时按 repr 转字符串再解析，避免二进制误差进入金额。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        text = repr(value) if isinstance(value, float) else str(value)
    else:
        text = str(value).strip().replace(",", "").replace("，", "")
    m = _NUMBER_RE.match(text)
    if not m:
        return None
    try:
        d = Decimal(m.group(1)) * _UNITS.get(m.group(2) or "", Decimal(1))
    except InvalidOperation:
        return None
    if not d.is_finite() or d <= 0:
        return None
    return format(d.normalize(), "f")


_ARABIC_IN_TEXT_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(万|千|百|亿)?")
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}  # fmt: skip
_CN_SMALL = {"十": 10, "百": 100, "千": 1000}
_CN_BIG = {"万": 10000, "亿": 100000000}
_CN_RUN_RE = re.compile(r"[零〇一二两三四五六七八九十百千万亿]+(?:点[零〇一二三四五六七八九]+)?")


def parse_chinese_number(text: str) -> Decimal | None:
    """中文数字转数值："五万" → 50000，"两万五千" → 25000，"一万零五百" → 10500，"三点五万" 不支持（返回 None）。"""
    integer, _, frac = text.partition("点")
    if frac and any(ch in _CN_SMALL or ch in _CN_BIG for ch in frac):
        return None
    total, section, number = 0, 0, 0
    for ch in integer:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _CN_SMALL:
            section += (number or 1) * _CN_SMALL[ch]
            number = 0
        elif ch in _CN_BIG:
            total = (total + section + number) * _CN_BIG[ch]
            section, number = 0, 0
        else:  # pragma: no cover - 正则已限定字符
            return None
    value = Decimal(total + section + number)
    if frac:
        value += Decimal("0." + "".join(str(_CN_DIGITS[ch]) for ch in frac))
    return value if value > 0 else None


def number_in_text(value: str, text: str) -> bool:
    """规范化后的金额、份额能否在原话里找到出处（阿拉伯数字或中文数字，带不带万、千单位都算）。

    LLM 给出的金额、份额在原话里找不到出处时视为编造，丢弃后追问（FR-502 不自行补值）。
    只看数值是否出现过，所以产品代码、手机号里的数字不会让编造的金额蒙混过关。
    """
    try:
        target = Decimal(value)
    except InvalidOperation:
        return False
    for m in _ARABIC_IN_TEXT_RE.finditer(text or ""):
        digits, unit = m.group(1), m.group(2) or ""
        # 也看数字串的后缀：产品代码紧挨着金额（"F0000035000元"）时，金额是后半段
        for i in range(len(digits)):
            if not digits[i].isdigit():
                continue
            num = normalize_number(digits[i:] + unit)
            if num is not None and Decimal(num) == target:
                return True
    for m in _CN_RUN_RE.finditer(text or ""):
        cn = parse_chinese_number(m.group(0))
        if cn is not None and cn == target:
            return True
    return False


def sanitize_args(spec: IntentSpec, raw: dict[str, Any]) -> dict[str, Any]:
    """只留工具定义里的参数；去空白、去空值；枚举值不合法的丢掉；金额、份额规范化（认不出的丢掉，按缺参追问）。"""
    out: dict[str, Any] = {}
    for name, schema in spec.properties.items():
        value = raw.get(name)
        if value is None:
            continue
        if name in spec.numeric:
            num = normalize_number(value)
            if num is not None:
                out[name] = num
            continue
        text = str(value).strip().strip(_QUOTES).strip()[:MAX_TEXT]  # LLM 偶尔把引号也填进值里
        if not text:
            continue
        if "enum" in schema and text not in schema["enum"]:
            continue
        out[name] = text
    return out


def missing_fields(spec: IntentSpec, params: dict[str, Any]) -> tuple[tuple[str, ...], str] | None:
    """第一组没满足的必填参数和对应的追问；都满足返回 None。"""
    for fields, question in spec.required:
        if not any(params.get(f) for f in fields):
            return fields, question
    return None
