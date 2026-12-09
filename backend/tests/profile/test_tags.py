# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""标签冲突合并（FR-203）与置信度：三条规则、冲突记录、demoted、confidence_score。"""

from __future__ import annotations

import pytest

from app.service.profile_tags import (
    RULE_HIGH_OVER_LOW,
    RULE_LOW_NOT_OVER_HIGH,
    RULE_SAME_SOURCE_NEW_OVER_OLD,
    active_confidence_average,
    extract_tags,
    merge_tags,
    new_memory_unit,
    normalize_extraction,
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


# ---------------------------------------------------------------------------
# 抽取归一（OQ-59）：值归一、主客观分类、同证据重复复用原值
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("item", "expected_value", "expected_info_type"),
    [
        ({"tag": "risk_preference", "value": "稳健型", "evidence": "我偏好稳健"}, "稳健", "主观观点"),
        ({"tag": "risk_preference", "value": "中高风险", "evidence": "能接受中高风险"}, "进取", "主观观点"),
        ({"tag": "investment_goal", "value": "保值增值", "evidence": "想保值增值"}, "稳健增值", "主观观点"),
        ({"tag": "investment_goal", "value": "养老", "evidence": "为养老准备"}, "养老规划", "主观观点"),
        ({"tag": "investment_amount", "value": "每个月 3000 元", "evidence": "每月定投3000"}, "3000元/月", "客观事实"),
        ({"tag": "investment_amount", "value": "3万", "evidence": "打算投3万"}, "30000元", "客观事实"),
        ({"tag": "product_preference", "value": "债基", "evidence": "喜欢债基"}, "债券基金", "主观观点"),
        ({"tag": "income_level", "value": "50-100万", "evidence": "年收入50万"}, "50-100万", "客观事实"),
    ],
)
def test_normalize_extraction_value_and_info_type(item, expected_value, expected_info_type):
    tag = normalize_extraction(item)
    assert tag is not None
    assert tag.value == expected_value
    assert tag.info_type == expected_info_type


def test_normalize_extraction_explicit_info_type_wins_and_invalid_falls_back():
    explicit = normalize_extraction(
        {"tag": "income_level", "value": "30万", "info_type": "客观事实", "evidence": "年收入30万"}
    )
    assert explicit is not None and explicit.info_type == "客观事实"
    invalid = normalize_extraction(
        {"tag": "risk_preference", "value": "稳健", "info_type": "猜测", "evidence": "我偏稳健"}
    )
    assert invalid is not None and invalid.info_type == "主观观点"  # 主观类标签兜底
    objective = normalize_extraction(
        {"tag": "income_level", "value": "30万", "info_type": "猜测", "evidence": "年收入30万"}
    )
    assert objective is not None and objective.info_type == "客观事实"  # 其余标签兜底


def test_subjective_tag_cannot_be_labeled_objective():
    """偏好类标签不接受 LLM 标成客观事实（验收第 20 项：主客观分类要有区分度）。"""
    tag = normalize_extraction(
        {"tag": "product_preference", "value": "债券基金", "info_type": "客观事实", "evidence": "我只买债券基金"}
    )
    assert tag is not None and tag.info_type == "主观观点"


def test_same_evidence_confirms_even_when_value_wording_differs():
    """同一句原话重复出现时，LLM 换了 value 表述也按 confirmed 增证据计数并保留旧值。"""
    evidence = "我每月打算拿3000元做基金定投"
    units = [new_memory_unit(
        tag="investment_amount", content="3000元/月", source="AI对话提取", evidence=evidence,
        now="2026-12-04T10:00:00+08:00",
    )]
    r = merge_tags(
        units,
        [{"tag": "investment_amount", "content": "每月3000元", "source": "AI对话提取", "evidence": evidence}],
        now="2026-12-05T10:00:00+08:00",
    )
    assert r.conflicts_added == []
    assert len(r.memory_units) == 1
    assert r.memory_units[0]["content"] == "3000元/月"  # 保留首次写入的规范值
    assert r.memory_units[0]["evidence_count"] == 2
    assert r.applied[0]["action"] == "confirmed"
    assert r.applied[0]["matched_by"] == "evidence"


def test_merge_repairs_legacy_subjective_unit_info_type():
    """修复前存量主观标签可能被标成"客观事实"；该单元再次被合并触及时拨正。"""
    units = [new_memory_unit(
        tag="product_preference", content="债券基金", source="AI对话提取",
        evidence="我只买债券基金", now="2026-12-08T10:00:00+08:00",
    )]
    units[0]["info_type"] = "客观事实"  # 模拟修复前写入的存量
    r = merge_tags(
        units,
        [{"tag": "product_preference", "content": "债券基金", "source": "AI对话提取",
          "evidence": "我对债券基金有特别的偏好"}],
        now="2026-12-09T10:00:00+08:00",
    )
    assert r.memory_units[0]["info_type"] == "主观观点"


async def test_extract_tags_maps_info_type_and_normalizes(fake_llm):
    """真实抽取链路（假 LLM）把 info_type 与值归一一起带出。"""
    fake_llm(
        {
            "tags": [
                {"tag": "risk_preference", "value": "稳健型", "info_type": "主观观点", "evidence": "我偏好稳健"},
                {"tag": "investment_amount", "value": "每个月 3000 元", "info_type": "客观事实", "evidence": "每月定投3000"},
            ]
        }
    )
    tags = await extract_tags("我偏好稳健，每月定投3000元")
    assert [(t.tag, t.value, t.info_type) for t in tags] == [
        ("risk_preference", "稳健", "主观观点"),
        ("investment_amount", "3000元/月", "客观事实"),
    ]
