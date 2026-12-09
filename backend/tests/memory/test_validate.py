# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""六维校验（FR-705）：枚举、范围、时间、来源、标签、格式六类各 1 个非法样例被拒并给出原因；
校验接到 merge_tags 写入 memory_units 之前，只挡新单元、不改已有数据。
"""

from __future__ import annotations

import pytest

from app.service.confidence import validate_unit
from app.service.profile_tags import merge_tags, new_memory_unit

pytestmark = pytest.mark.db

NOW = "2026-12-04T10:00:00+08:00"


def _valid_unit(**overrides) -> dict:
    unit = new_memory_unit(tag="risk_preference", content="保守", source="AI对话提取", evidence="原话", now=NOW)
    unit.update(overrides)
    return unit


def test_valid_unit_passes():
    result = validate_unit(_valid_unit())
    assert result == {"valid": True, "errors": []}


def test_valid_subjective_unit_passes():
    """主观观点是合法枚举值（FR-707 主客观分类）。"""
    assert validate_unit(_valid_unit(info_type="主观观点")) == {"valid": True, "errors": []}


# 六维各 1 个非法样例：(修改内容, 错误原因应包含的维度前缀与要点)
INVALID_CASES = [
    ({"info_type": "猜测"}, "枚举", "info_type"),  # 枚举：info_type 不在 客观事实/主观观点
    ({"confidence": 1.5}, "范围", "confidence"),  # 范围：confidence 超出 [0, 1]
    ({"update_time": "2026-12-03T10:00:00+08:00"}, "时间", "update_time"),  # 时间：更新早于创建
    ({"source": "行为推断"}, "来源", "source"),  # 来源：不在需求 4 档（OQ-12 不做行为推断）
    ({"tag": "风险偏好"}, "标签", "tag"),  # 标签：必须是英文蛇形命名
    ({"id": None}, "格式", "id"),  # 格式：缺少必填字段 / id 为空
]


@pytest.mark.parametrize(("override", "dimension", "detail"), INVALID_CASES)
def test_invalid_unit_rejected_with_reason(override, dimension, detail):
    unit = _valid_unit(**override)
    result = validate_unit(unit)
    assert result["valid"] is False
    assert any(e.startswith(f"{dimension}：") and detail in e for e in result["errors"]), result["errors"]


def test_missing_required_field_is_format_error():
    unit = _valid_unit()
    del unit["content"]
    result = validate_unit(unit)
    assert result["valid"] is False
    assert any(e.startswith("格式：") and "content" in e for e in result["errors"])


def test_six_dimensions_can_report_together():
    """六个维度同时非法时逐维返回，不因第一条错误短路。"""
    unit = _valid_unit(
        info_type="猜测",
        confidence=2,
        update_time="2026-12-03T10:00:00+08:00",
        source="行为推断",
        tag="风险偏好",
        id=None,
    )
    result = validate_unit(unit)
    assert result["valid"] is False
    dimensions = {error.split("：", 1)[0] for error in result["errors"]}
    assert {"枚举", "范围", "时间", "来源", "标签", "格式"} <= dimensions


def test_merge_tags_rejects_invalid_new_unit_and_keeps_existing_untouched():
    """接入点（FR-705）：非法新单元进 rejected 并带原因，不进 memory_units，不写冲突记录；
    已有单元原样保留（只拒绝新写入，不改已有数据）。"""
    existing = [new_memory_unit(tag="risk_preference", content="保守", source="风评问卷", evidence="问卷", now=NOW)]
    # 非法来源的新标签：会被 validate_unit 拒绝
    result = merge_tags(existing, [{"tag": "investment_goal", "content": "保本", "source": "行为推断", "evidence": ""}], now="2026-12-05T10:00:00+08:00")
    assert len(result.rejected) == 1
    assert result.rejected[0]["tag"] == "investment_goal"
    assert "校验失败" in result.rejected[0]["reason"] and "来源" in result.rejected[0]["reason"]
    assert result.conflicts_added == []
    assert result.applied == []
    assert result.memory_units == existing  # 已有单元原样
    # 合法的新标签照常写入
    ok = merge_tags(existing, [{"tag": "investment_goal", "content": "稳健增值", "source": "AI对话提取", "evidence": "我想稳健一点"}], now="2026-12-05T10:00:00+08:00")
    assert ok.rejected == [] and len(ok.memory_units) == 2
