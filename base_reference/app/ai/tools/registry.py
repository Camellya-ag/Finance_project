# 导入用途说明
# json：工具结果序列化。
# logging：记录工具调用。
# core.errors.BusinessError：工具参数或天气查询失败。
# service.weather_service._fetch_weather_sync：与 api/dev 同源的天气逻辑。

"""DeepSeek 内置工具：城市天气（Open-Meteo）与简单数值运算（链式调用演示）。"""

import json
import logging
from typing import Any, Literal

from app.core.exceptions.errors import BusinessError
from app.ai.nl2sql.executor import validate_and_execute_readonly_sql
from app.ai.nl2sql.metadata import build_nl2sql_schema_hint
from app.ai.tools.weather.service import _fetch_weather_sync

llm_logger = logging.getLogger("app.llm")

NumberOp = Literal["add", "subtract", "multiply", "divide"]
_NUMBER_OP_ALIASES: dict[str, NumberOp] = {
    "add": "add",
    "+": "add",
    "加": "add",
    "subtract": "subtract",
    "-": "subtract",
    "减": "subtract",
    "multiply": "multiply",
    "*": "multiply",
    "×": "multiply",
    "乘": "multiply",
    "divide": "divide",
    "/": "divide",
    "÷": "divide",
    "除": "divide",
}

DEEPSEEK_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_city_weather",
            "description": "查询指定城市或地区的当前天气（气温、湿度、风力、天气现象等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {
                        "type": "string",
                        "description": "城市或地区名称，例如 深圳、北京、Shanghai",
                    }
                },
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "divide_number",
            "description": (
                "对两个数做四则运算（加 add、减 subtract、乘 multiply、除 divide），返回结果。"
                "常用于对气温等数值做简单计算（例如「乘 2」「除以 2」）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["add", "subtract", "multiply", "divide"],
                        "description": "运算类型",
                    },
                    "value": {
                        "type": "number",
                        "description": "第一个运算数，例如从 get_city_weather 得到的 temperature_c",
                    },
                    "operand": {
                        "type": "number",
                        "description": "第二个运算数（除法时为除数）",
                    },
                },
                "required": ["operation", "value", "operand"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_database",
            "description": "对学籍业务库执行只读 SELECT，返回 columns 与 rows。",
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {
                        "type": "string",
                        "description": (
                            "单条 MySQL SELECT，仅允许 students/classes/scores/teachers/employments 表"
                        ),
                    }
                },
                "required": ["sql"],
            },
        },
    },
]

# 兼容旧引用名
WEATHER_TOOLS = DEEPSEEK_TOOLS

_TOOL_SYSTEM_HINT = (
    "\n\n当用户询问某地天气时，请调用 get_city_weather 获取实时数据后再用中文回答。"
    "回答时用紧凑 Markdown 列表（各项之间不要空行），可带简短 emoji 前缀，例如：🌤️ 天气、🌡️ 气温、💧 湿度、💨 风速。"
    "若用户要求对气温等数字做加减乘除，在取得数值后调用 divide_number（operation 取 add/subtract/multiply/divide），"
    "可链式多次工具调用。不要编造未调用工具时的具体气温或运算结果。"
)

_NL2SQL_TOOL_HINT = (
    "\n\n当用户询问学生、班级、成绩、教师、就业等数据统计或明细时，必须先调用 query_database 执行 SELECT，"
    "再基于返回的 columns/rows 用中文回答，不要编造未查询到的数字。"
    "若结果适合可视化（分布、对比、趋势），在文字说明之后追加 fenced 代码块：语言标识 chart，内容为 ECharts option 的纯 JSON（无注释、无函数），"
    "数据须来自本次查询结果；不适合出图时不要输出 chart 块。"
)

_CACHED_FULL_TOOL_HINT: str | None = None


def get_tool_system_hint() -> str:
    global _CACHED_FULL_TOOL_HINT
    if _CACHED_FULL_TOOL_HINT is None:
        _CACHED_FULL_TOOL_HINT = (
            _TOOL_SYSTEM_HINT + _NL2SQL_TOOL_HINT + build_nl2sql_schema_hint()
        )
    return _CACHED_FULL_TOOL_HINT


def augment_system_messages(api_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """在首条 system 消息末尾追加工具说明；若无 system 则插入一条。"""
    full_hint = get_tool_system_hint()
    copied = [dict(item) for item in api_messages]
    for item in copied:
        if item.get("role") == "system":
            content = item.get("content")
            if isinstance(content, str) and full_hint.strip() not in content:
                item["content"] = content + full_hint
            return copied
    copied.insert(0, {"role": "system", "content": full_hint.strip()})
    return copied


def execute_get_city_weather(arguments_raw: str) -> dict[str, Any]:
    """执行 get_city_weather，返回可 JSON 序列化的 dict。"""
    try:
        args = json.loads(arguments_raw) if arguments_raw else {}
    except ValueError as exc:
        raise BusinessError("工具参数不是合法 JSON", status_code=422) from exc
    if not isinstance(args, dict):
        raise BusinessError("工具参数格式错误", status_code=422)
    city = args.get("city")
    if not isinstance(city, str) or not city.strip():
        raise BusinessError("工具缺少 city 参数", status_code=422)
    try:
        data = _fetch_weather_sync(city.strip())
        return data.model_dump()
    except BusinessError as exc:
        return {"error": exc.message, "status_code": exc.status_code}


def _parse_number_op(raw: object) -> NumberOp | None:
    if not isinstance(raw, str):
        return None
    key = raw.strip().lower()
    return _NUMBER_OP_ALIASES.get(key) or _NUMBER_OP_ALIASES.get(raw.strip())


def execute_divide_number(arguments_raw: str) -> dict[str, Any]:
    """执行 divide_number（四则运算），返回可 JSON 序列化的 dict。"""
    try:
        args = json.loads(arguments_raw) if arguments_raw else {}
    except ValueError as exc:
        raise BusinessError("工具参数不是合法 JSON", status_code=422) from exc
    if not isinstance(args, dict):
        raise BusinessError("工具参数格式错误", status_code=422)

    operation_raw = args.get("operation")
    op = _parse_number_op(operation_raw) if operation_raw is not None else None
    if op is None and args.get("divisor") is not None and args.get("operation") is None:
        op = "divide"

    value_raw = args.get("value")
    operand_raw = args.get("operand")
    if operand_raw is None and args.get("divisor") is not None:
        operand_raw = args.get("divisor")
    if op is None:
        raise BusinessError("工具缺少合法的 operation", status_code=422)
    try:
        value = float(value_raw)
        operand = float(operand_raw)
    except (TypeError, ValueError) as exc:
        raise BusinessError("工具缺少合法的 value 或 operand", status_code=422) from exc

    if op == "add":
        result = value + operand
    elif op == "subtract":
        result = value - operand
    elif op == "multiply":
        result = value * operand
    else:
        if operand == 0:
            return {
                "error": "除数不能为 0",
                "operation": op,
                "value": value,
                "operand": operand,
            }
        result = value / operand

    return {
        "operation": op,
        "value": value,
        "operand": operand,
        "result": result,
    }


def execute_query_database(arguments_raw: str) -> dict[str, Any]:
    try:
        args = json.loads(arguments_raw) if arguments_raw else {}
    except ValueError as exc:
        raise BusinessError("工具参数不是合法 JSON", status_code=422) from exc
    if not isinstance(args, dict):
        raise BusinessError("工具参数格式错误", status_code=422)
    sql = args.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        raise BusinessError("工具缺少 sql 参数", status_code=422)
    return validate_and_execute_readonly_sql(sql.strip())


def run_tool_call(name: str, arguments_raw: str) -> dict[str, Any]:
    llm_logger.info("deepseek tool call name=%s", name)
    if name == "get_city_weather":
        result = execute_get_city_weather(arguments_raw)
    elif name == "divide_number":
        try:
            result = execute_divide_number(arguments_raw)
        except BusinessError as exc:
            result = {"error": exc.message, "status_code": exc.status_code}
    elif name == "query_database":
        try:
            result = execute_query_database(arguments_raw)
        except BusinessError as exc:
            result = {"error": exc.message, "status_code": exc.status_code}
    else:
        llm_logger.warning("deepseek tool unknown name=%s", name)
        return {"error": f"未知工具：{name}"}
    llm_logger.info("deepseek tool completed name=%s", name)
    return result
