# 导入用途说明
# __future__.annotations：推迟注解求值，便于标注 loc 和错误字典的类型。

"""将 Pydantic / FastAPI 校验错误转为中文 message（字段名保持 API 原名，不翻译）。"""

from __future__ import annotations

# 框架常见的整句英文 detail。只对照整句，未收录的原文保持不动。
HTTP_DETAIL_ZH: dict[str, str] = {
    "Not Found": "接口不存在",
    "Method Not Allowed": "请求方法不允许",
    "Unauthorized": "未授权",
    "Forbidden": "无访问权限",
}


def field_label(loc: tuple | list) -> str:
    """从错误位置取出业务字段名。去掉 body、query、path 这些位置标记；没有字段名时称参数。"""
    parts = [str(x) for x in loc if x not in ("body", "query", "path")]
    if not parts:
        return "参数"
    return parts[-1]


def _has_cjk(text: str) -> bool:
    """文案里是否已有中文。自定义校验信息已是中文时不再套一层固定句式。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def translate_validation_error(err: dict) -> str:
    """把单条校验错误译成中文。字段名保持接口原名。

    自定义校验的说明若已含中文则原样返回。
    缺字段、数值范围、类型、长度、枚举、多余字段、非法 JSON 和日期使用固定句式。
    认不出的类型：已有中文就带上字段名，否则只说明不符合要求。
    """
    err_type = err.get("type") or ""
    msg = str(err.get("msg") or "")
    ctx = err.get("ctx") or {}
    label = field_label(err.get("loc") or ())

    # 业务自己抛出的说明优先；没有中文时不再暴露框架原文。
    if err_type.startswith("value_error") or err_type == "assertion_error":
        if msg and _has_cjk(msg):
            return msg
        return msg or f"{label}不符合要求"

    # 缺字段、范围、类型和长度都落到固定中文句式，阈值来自错误上下文。
    if err_type == "missing":
        return f"{label}不能为空"

    if err_type == "greater_than":
        return f"{label}必须大于{ctx.get('gt')}"
    if err_type == "greater_than_equal":
        return f"{label}必须大于等于{ctx.get('ge')}"
    if err_type == "less_than":
        return f"{label}必须小于{ctx.get('lt')}"
    if err_type == "less_than_equal":
        return f"{label}必须小于等于{ctx.get('le')}"

    if err_type in ("int_parsing", "int_type"):
        return f"{label}必须是整数"
    if err_type in ("float_parsing", "float_type"):
        return f"{label}必须是数字"
    if err_type in ("bool_parsing", "bool_type"):
        return f"{label}必须是布尔值"
    if err_type in ("string_type", "string_unicode"):
        return f"{label}必须是文本"
    if err_type == "string_too_short":
        return f"{label}长度不能少于{ctx.get('min_length')}个字符"
    if err_type == "string_too_long":
        return f"{label}长度不能超过{ctx.get('max_length')}个字符"
    if err_type == "string_pattern_mismatch":
        return f"{label}格式不正确"

    # 枚举和字面量把允许值带出来；多余字段、非法 JSON、日期单独说明。
    if err_type == "literal_error":
        expected = ctx.get("expected")
        if expected:
            return f"{label}取值无效，允许的值：{expected}"
        return f"{label}取值无效"

    if err_type == "enum":
        expected = ctx.get("expected")
        if expected:
            return f"{label}取值无效，允许的值：{expected}"
        return f"{label}取值无效"

    if err_type == "extra_forbidden":
        return "请求体包含未允许的字段"

    if err_type == "json_invalid":
        return "请求 JSON 格式无效"

    if err_type == "date_from_datetime_parsing":
        return f"{label}日期格式无效"
    if err_type == "date_parsing":
        return f"{label}日期格式无效"

    if msg and _has_cjk(msg):
        return f"{label}：{msg}" if label != "参数" else msg
    if msg:
        return f"{label}不符合要求"
    return f"{label}校验失败"


def validation_errors_message(errors: list) -> str:
    """多条错误去重后用中文分号拼成一句。没有可用条目时给统一的校验失败文案。"""
    if not errors:
        return "参数校验失败"
    parts = [translate_validation_error(item) for item in errors if isinstance(item, dict)]
    return "；".join(dict.fromkeys(parts)) if parts else "参数校验失败"


def normalize_http_detail_message(message: str) -> str:
    """只翻译对照表里的整句英文。表外文案保持原样，避免误改业务自己的说明。"""
    stripped = message.strip()
    return HTTP_DETAIL_ZH.get(stripped, message)
