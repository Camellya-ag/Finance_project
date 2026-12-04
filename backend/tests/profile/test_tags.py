# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""标签冲突合并（FR-203）与置信度：三条规则、冲突记录、demoted、confidence_score。"""

from __future__ import annotations

import pytest

from app.service.profile_tags import (
    RULE_HIGH_OVER_LOW,
    RULE_LOW_NOT_OVER_HIGH,
    RULE_SAME_SOURCE_NEW_OVER_OLD,
    active_confidence_average,
    merge_tags,
    new_memory_unit,
)

pytestmark = pytest.mark.db


def _unit(tag, content, source, evidence="原话"):
    return new_memory_unit(tag=tag, content=content, source=source, evidence=evidence, now="2026-12-04T10:00:00+08:00")


def _active(units, tag):
    actives = [u for u in units if u["tag"] == tag and u["status"] == "active"]
    assert len(actives) == 1, "同一标签只能有一个 active"
    return actives[0]


def test_high_confidence_overrides_low():
    units = [_unit("risk_preference", "稳健", "用户自述")]
    r = merge_tags(units, [{"tag": "risk_preference", "content": "保守", "source": "风评问卷", "evidence": "问卷"}])
    active = _active(r.memory_units, "risk_preference")
    assert active["content"] == "保守" and active["source"] == "风评问卷"
    demoted = [u for u in r.memory_units if u["status"] == "demoted"]
    assert len(demoted) == 1 and demoted[0]["content"] == "稳健"
    assert len(r.conflicts_added) == 1
    conflict = r.conflicts_added[0]
    assert conflict["rule"] == RULE_HIGH_OVER_LOW
    assert conflict["kept"]["content"] == "保守" and conflict["dropped"]["content"] == "稳健"
    assert demoted[0]["conflict_count"] == 1


def test_same_source_new_overrides_old():
    units = [_unit("investment_goal", "保值", "AI对话提取")]
    r = merge_tags(units, [{"tag": "investment_goal", "content": "稳健增值", "source": "AI对话提取", "evidence": "新话"}])
    active = _active(r.memory_units, "investment_goal")
    assert active["content"] == "稳健增值"
    assert r.conflicts_added[0]["rule"] == RULE_SAME_SOURCE_NEW_OVER_OLD
    assert [u["status"] for u in r.memory_units if u["tag"] == "investment_goal"].count("demoted") == 1


def test_low_confidence_cannot_override_high_but_is_recorded():
    units = [_unit("risk_preference", "保守", "风评问卷")]
    r = merge_tags(units, [{"tag": "risk_preference", "content": "激进", "source": "用户自述", "evidence": "我能亏"}])
    active = _active(r.memory_units, "risk_preference")
    assert active["content"] == "保守" and active["source"] == "风评问卷"  # 没有被覆盖
    assert not [u for u in r.memory_units if u["status"] == "demoted"]
    assert len(r.rejected) == 1 and r.rejected[0]["reason"] == RULE_LOW_NOT_OVER_HIGH
    assert len(r.conflicts_added) == 1  # 拒绝也写入冲突记录
    conflict = r.conflicts_added[0]
    assert conflict["rule"] == RULE_LOW_NOT_OVER_HIGH
    assert conflict["kept"]["content"] == "保守" and conflict["dropped"]["content"] == "激进"
    assert active["conflict_count"] == 1


def test_new_tag_added_without_conflict():
    r = merge_tags([], [{"tag": "risk_preference", "content": "保守", "source": "用户自述", "evidence": "原话"}])
    assert len(r.memory_units) == 1 and r.conflicts_added == []
    assert r.applied[0]["action"] == "added"


def test_same_source_same_content_confirms_without_conflict():
    units = [_unit("risk_preference", "保守", "AI对话提取")]
    r = merge_tags(units, [{"tag": "risk_preference", "content": "保守", "source": "AI对话提取", "evidence": "又说一遍"}])
    assert r.conflicts_added == []
    assert len(r.memory_units) == 1
    assert r.memory_units[0]["evidence_count"] == 2
    assert r.applied[0]["action"] == "confirmed"


def test_equal_confidence_different_source_new_overrides():
    """同为 0.6/0.4 档但不同来源字符串不存在；AI对话提取覆盖 AI对话提取是同源。
    不同来源同置信度在本期 4 档里不可能出现（档位与来源一一对应），按新覆盖旧之外的
    高置信规则处理：new_conf == old_conf 时不同来源走"高置信覆盖低置信"（不小于即覆盖）。"""
    units = [_unit("risk_preference", "保守", "AI对话提取")]
    r = merge_tags(units, [{"tag": "risk_preference", "content": "稳健", "source": "AI对话提取", "evidence": "改口"}])
    assert _active(r.memory_units, "risk_preference")["content"] == "稳健"


def test_confidence_average_active_only():
    units = [
        _unit("a", "x", "风评问卷"),  # 0.9
        _unit("b", "y", "用户自述"),  # 0.4
    ]
    r = merge_tags(units, [{"tag": "b", "content": "z", "source": "风评问卷", "evidence": ""}])
    # b 被覆盖为风评问卷 0.9；demoted 的旧值不参与平均
    assert active_confidence_average(r.memory_units) == 0.9
    assert active_confidence_average([]) is None
    half = active_confidence_average([_unit("a", "x", "风评问卷"), _unit("b", "y", "用户自述")])
    assert half == 0.65  # (0.9 + 0.4) / 2，保留两位小数


def test_evidence_is_masked():
    unit = new_memory_unit(
        tag="t", content="x", source="用户自述", evidence="我的手机号是13812345678，不能接受亏损"
    )
    assert "138****5678" in unit["evidence"]
    assert "13812345678" not in unit["evidence"]
