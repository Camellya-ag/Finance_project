"""脱敏规则（架构 4.10）与日志脱敏过滤器。"""

from __future__ import annotations

import logging

from app.core.logging.logging_config import MaskingFormatter, SensitiveDataFilter
from app.core.mask import (
    PlaceholderMasker,
    mask_bank_card,
    mask_id_card,
    mask_name,
    mask_phone,
    mask_text,
)

ID = "11010519900512123X"
PHONE = "13812345678"
CARD = "6222020000000013245"


def test_id_card_keeps_first3_last4():
    assert mask_id_card(ID) == "110" + "*" * 11 + "123X"
    assert len(mask_id_card(ID)) == 18


def test_phone_keeps_first3_last4():
    assert mask_phone(PHONE) == "138****5678"


def test_name_keeps_surname_only():
    assert mask_name("王建国") == "王**"
    assert mask_name("张三") == "张*"
    assert mask_name("欧阳娜娜") == "欧***"
    assert mask_name("李") == "李*"


def test_bank_card_keeps_last4():
    assert mask_bank_card(CARD) == "*" * 15 + "3245"
    assert mask_bank_card("6222 0200 0000 0013 245") == "*" * 15 + "3245"


def test_short_and_none_values_fully_masked():
    assert mask_id_card(None) is None
    assert mask_phone("1234567") == "*******"
    assert mask_bank_card("123") == "***"


def test_mask_text_finds_all_kinds():
    text = f"客户证件{ID}，手机+86 {PHONE}，卡号{CARD}，金额10000.01元"
    out = mask_text(text)
    assert ID not in out and PHONE not in out and CARD not in out
    assert "110***********123X" in out
    assert "+86 138****5678" in out
    assert "***************3245" in out
    assert "10000.01" in out  # 金额不受影响


def test_mask_text_does_not_cut_longer_digit_runs_as_phone():
    # 20 位数字不是手机号也不是银行卡，不应被部分替换
    assert mask_text("12345678901234567890") == "12345678901234567890"


def test_mask_text_keeps_business_numbers_intact():
    # 业务编号（预警/工单/流水）不是敏感数据：编号中连续 16 位以上的数字段不得被银行卡正则吃掉
    # （2026-12-08 横扫实测复现：ALT2026120815391750b1b0 被显示为 ALT************1750b1b0）
    text = "预警 ALT2026120815391750b1b0 已确认，流水号 T20261208182939c2a94a7b，工单号 WO20261208182939cc71f8"
    assert mask_text(text) == text


def test_mask_text_business_number_does_not_shield_adjacent_card():
    # 同一句话里业务编号保留、真正的银行卡号仍要掩码
    out = mask_text("预警 ALT2026120815391750b1b0 涉及卡号 6222020000000013245 和手机 13812345678")
    assert "ALT2026120815391750b1b0" in out
    assert "6222020000000013245" not in out
    assert "13812345678" not in out


def test_placeholder_masker_skips_business_numbers():
    # 送 LLM 的文本里业务编号原样保留（不换成占位符），敏感卡号仍占位
    m = PlaceholderMasker()
    masked = m.mask("预警 ALT2026120815391750b1b0 关联卡号 6222020000000013245")
    assert "ALT2026120815391750b1b0" in masked
    assert "6222020000000013245" not in masked
    assert m.restore(masked) == "预警 ALT2026120815391750b1b0 关联卡号 6222020000000013245"


def test_placeholder_roundtrip_and_reuse():
    m = PlaceholderMasker()
    text = f"王建国（手机{PHONE}，证件{ID}，卡{CARD}）要买基金；再确认一次王建国的手机{PHONE}"
    masked = m.mask(text, customer_names=["王建国"])
    for secret in ("王建国", PHONE, ID, CARD):
        assert secret not in masked
    assert "<CUST_1>" in masked
    assert "<PHONE_1 尾号5678>" in masked
    assert masked.count("<PHONE_1 尾号5678>") == 2  # 同值同占位符
    assert m.restore(masked) == text


def test_placeholder_restore_accepts_tail_less_form_and_ignores_unknown():
    m = PlaceholderMasker()
    m.mask(f"手机{PHONE}")
    assert m.restore("请联系 <PHONE_1>") == f"请联系 {PHONE}"
    assert m.restore("<PHONE_9>") == "<PHONE_9>"
    assert m.restore("<CUST_1>") == "<CUST_1>"


def test_placeholder_maps_are_per_instance():
    a, b = PlaceholderMasker(), PlaceholderMasker()
    a.mask(f"手机{PHONE}")
    assert b.restore("<PHONE_1>") == "<PHONE_1>"


def test_logging_filter_and_formatter_mask_args_and_tracebacks():
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "客户手机 %s", (PHONE,), None)
    assert SensitiveDataFilter().filter(record)
    assert PHONE not in record.getMessage()

    try:
        raise ValueError(f"bad id {ID}")
    except ValueError:
        import sys

        exc_info = sys.exc_info()
    record2 = logging.LogRecord("t", logging.ERROR, __file__, 1, "boom", None, exc_info)
    record2.trace_id = "-"
    line = MaskingFormatter("%(trace_id)s %(message)s").format(record2)
    assert ID not in line and "110***********123X" in line
