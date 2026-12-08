"""脱敏规则（架构 4.10，需求 §1.5.1）。

规则：证件号、手机号保留前 3 后 4；姓名只留姓；银行卡只留后 4。
掩码后的长度与原值相同（被遮住的位用 *），不足以保留前后位的短值整体遮住。

两种用法：
1. 展示、日志、归档：mask_* 函数和 mask_text（自由文本里按格式识别证件号、手机号、银行卡）。
2. 送外部 LLM / Embedding：PlaceholderMasker 把敏感值换成可还原的占位符，
   映射只存在这个对象里。每个请求新建一个，用完即丢，不写 Redis、不落库。
"""

from __future__ import annotations

import re

MASK = "*"

# 18 位身份证号：17 位数字 + 数字或 X。前后不能紧挨数字，避免截取更长数字串的一段。
_ID_CARD_RE = re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])")
# 银行卡号：16–19 位数字（先于手机号匹配，避免卡号中间的 11 位被当成手机号）
_BANK_CARD_RE = re.compile(r"(?<!\d)\d{16,19}(?!\d)")
# 大陆手机号：1[3-9] 开头的 11 位，可带 +86 / 86 前缀
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?(1[3-9]\d{9})(?!\d)")
# 业务编号（预警 ALT…、工单 WO…、流水 T…、会话等）：大写字母前缀紧跟数字与 hex 尾缀的整词，
# 不是敏感数据，掩码/占位符替换时整词跳过（否则编号中连续 16 位数字段会被银行卡正则误伤，OQ 横扫实测复现）。
# 判定保守：要求前缀是 1–3 个大写字母、后接至少 8 位数字，词边界不含小写字母之外的其他字母数字。
_BIZ_NO_RE = re.compile(r"(?<![0-9A-Za-z])[A-Z]{1,3}\d{8,}[0-9a-z]*(?![0-9A-Za-z])")


def _keep(value: str, head: int, tail: int) -> str:
    n = len(value)
    if n <= head + tail:
        return MASK * n
    return value[:head] + MASK * (n - head - tail) + (value[-tail:] if tail else "")


def mask_id_card(value: str | None) -> str | None:
    """证件号：保留前 3 后 4，如 110***********123X。"""
    if value is None:
        return None
    return _keep(str(value).strip(), 3, 4)


def mask_phone(value: str | None) -> str | None:
    """手机号：保留前 3 后 4，如 138****5678。"""
    if value is None:
        return None
    return _keep(str(value).strip(), 3, 4)


def mask_name(value: str | None) -> str | None:
    """姓名：只留姓（第一个字），如 王建国 → 王**。复姓也只保留第一个字。"""
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return v
    return v[0] + MASK * max(len(v) - 1, 1)


def mask_bank_card(value: str | None) -> str | None:
    """银行卡：只留后 4，如 ************1234。"""
    if value is None:
        return None
    v = re.sub(r"\s+", "", str(value))
    return _keep(v, 0, 4)


def phone_tail(value: str) -> str:
    """手机尾号（后 4 位），同名消歧时显示"王** 尾号 1234"（FR-507）。"""
    digits = re.sub(r"\D", "", value)
    return digits[-4:]


def mask_text(text: str | None) -> str | None:
    """自由文本脱敏：按格式找出证件号、银行卡号、手机号并掩码。

    姓名在自由文本里无法可靠识别，由调用方对结构化字段用 mask_name 处理。
    """
    if not text:
        return text
    parts: list[str] = []
    pos = 0
    for hit in _BIZ_NO_RE.finditer(text):
        parts.append(_mask_segment(text[pos : hit.start()]))
        parts.append(hit.group(0))  # 业务编号原样保留，不参与掩码
        pos = hit.end()
    parts.append(_mask_segment(text[pos:]))
    return "".join(parts)


def _mask_segment(segment: str) -> str:
    """非业务编号区段的掩码逻辑（原 mask_text 主体）。"""
    out = _ID_CARD_RE.sub(lambda m: mask_id_card(m.group(0)), segment)
    out = _BANK_CARD_RE.sub(lambda m: mask_bank_card(m.group(0)), out)
    out = _PHONE_RE.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + mask_phone(m.group(1)), out)
    return out


# ---------------------------------------------------------------------------
# 送 LLM 的可还原占位符
# ---------------------------------------------------------------------------
_PLACEHOLDER_RE = re.compile(r"<(CUST|PHONE|IDCARD|CARD)_(\d+)(?: 尾号\d{4})?>")


class PlaceholderMasker:
    """把敏感值换成占位符，并能还原。一个请求一个实例。

    - 证件号 → <IDCARD_n>；银行卡 → <CARD_n>；手机号 → <PHONE_n 尾号1234>；
      调用方给出的客户姓名 → <CUST_n>。
    - 同一个值在同一实例里始终得到同一个占位符。
    - restore 认 <PHONE_n> 和 <PHONE_n 尾号1234> 两种写法（LLM 可能丢掉尾号）；不认识的占位符原样保留。
    """

    def __init__(self) -> None:
        self._forward: dict[tuple[str, str], str] = {}
        self._backward: dict[tuple[str, int], str] = {}
        self._counters: dict[str, int] = {}

    def _token(self, kind: str, value: str) -> str:
        key = (kind, value)
        if key in self._forward:
            return self._forward[key]
        n = self._counters.get(kind, 0) + 1
        self._counters[kind] = n
        self._backward[(kind, n)] = value
        token = f"<{kind}_{n} 尾号{phone_tail(value)}>" if kind == "PHONE" else f"<{kind}_{n}>"
        self._forward[key] = token
        return token

    def mask(self, text: str, customer_names: list[str] | tuple[str, ...] = ()) -> str:
        if not text:
            return text

        def _mask_piece(piece: str) -> str:
            piece = _ID_CARD_RE.sub(lambda m: self._token("IDCARD", m.group(0)), piece)
            piece = _BANK_CARD_RE.sub(lambda m: self._token("CARD", m.group(0)), piece)
            return _PHONE_RE.sub(lambda m: self._token("PHONE", m.group(1)), piece)

        # 业务编号整词跳过：编号中的数字段不能被当成银行卡/手机号换成占位符，
        # 否则 LLM 引用编号时会带上占位符、还原后语义混乱（与 mask_text 同一口径）
        parts: list[str] = []
        pos = 0
        for hit in _BIZ_NO_RE.finditer(text):
            parts.append(_mask_piece(text[pos : hit.start()]))
            parts.append(hit.group(0))
            pos = hit.end()
        parts.append(_mask_piece(text[pos:]))
        out = "".join(parts)
        # 长名字先替换，避免"王建"把"王建国"拆开
        for name in sorted({n for n in customer_names if n}, key=len, reverse=True):
            out = out.replace(name, self._token("CUST", name))
        return out

    def restore(self, text: str) -> str:
        if not text:
            return text

        def _back(m: re.Match[str]) -> str:
            return self._backward.get((m.group(1), int(m.group(2))), m.group(0))

        return _PLACEHOLDER_RE.sub(_back, text)

    @property
    def mapping(self) -> dict[str, str]:
        """占位符 → 原值（只读副本，调试和测试用，不要写日志）。"""
        return {token: value for (_kind, value), token in self._forward.items()}
