# ruff: noqa: E501  测试里的长断言行不折行，保持可读
"""问卷（FR-206）：分值覆盖、分档边界、接口不泄漏分值。"""

from __future__ import annotations

import pytest

from app.core.exceptions import BadRequestError
from app.model.enums import questionnaire_level
from app.service.assessment import answers_for_total, load_questionnaire, score_answers, validate_answers

pytestmark = pytest.mark.db


def test_full_low_is_0_full_high_is_100():
    assert score_answers(answers_for_total(0)) == 0
    assert questionnaire_level(0) == "C1"
    assert score_answers(answers_for_total(100)) == 100
    assert questionnaire_level(100) == "C5"


@pytest.mark.parametrize("target", [20, 21, 40, 41, 60, 61, 80, 81, 15, 18, 30, 35, 52, 70, 72, 88])
def test_band_targets_reachable(target):
    answers = answers_for_total(target)
    assert len(answers) == 16
    assert score_answers(answers) == target


@pytest.mark.parametrize(
    ("score", "expected"),
    [(0, "C1"), (20, "C1"), (21, "C2"), (40, "C2"), (41, "C3"), (60, "C3"), (61, "C4"), (80, "C4"), (81, "C5"), (100, "C5")],
)
def test_questionnaire_bands(score, expected):
    assert questionnaire_level(score) == expected


def test_scores_cover_all_bands():
    """0–100 里除最小步长以下的奇数（1/3/5）和 99 外都能凑出，每个分档都能取到。"""
    reachable = set()
    for target in range(0, 101):
        try:
            answers_for_total(target)
        except ValueError:
            continue
        reachable.add(target)
    assert {1, 3, 5, 99}.isdisjoint(reachable)
    assert len(reachable) >= 96
    for low, high in ((0, 20), (21, 40), (41, 60), (61, 80), (81, 100)):
        assert any(low <= s <= high for s in reachable)


def test_validate_answers_rejects_incomplete_duplicate_bad_option():
    full = answers_for_total(50)
    assert len(validate_answers(full)) == 16

    with pytest.raises(BadRequestError):
        validate_answers(full[:-1])  # 15 题
    dup = [dict(item) for item in full]
    dup[1] = dict(dup[0])
    with pytest.raises(BadRequestError):
        validate_answers(dup)  # 题号重复
    bad = [dict(item) for item in full]
    bad[0]["a"] = "E"
    with pytest.raises(BadRequestError):
        validate_answers(bad)  # 选项不在 A–D
    badq = [dict(item) for item in full]
    badq[0]["q"] = 17
    with pytest.raises(BadRequestError):
        validate_answers(badq)  # 题号超出 1–16


def test_questionnaire_structure():
    cfg = load_questionnaire()
    assert cfg["version"] == "v1"
    assert len(cfg["questions"]) == 16
    dims = {q["dimension"] for q in cfg["questions"]}
    assert dims == {"收入", "投资经验", "风险承受力", "投资目标"}
    for q in cfg["questions"]:
        assert len(q["options"]) == 4
        assert [o["key"] for o in q["options"]] == ["A", "B", "C", "D"]
        assert q["options"][0]["score"] == 0  # 全选最低 = 0 分


async def test_questionnaire_endpoint_hides_scores(client, world, redis_clean, login_as):
    resp = await client.get("/api/risk/questionnaire", headers=await login_as("cust1"))
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["questionnaire_version"] == "v1"
    assert len(data["questions"]) == 16
    assert "score" not in resp.text  # 不返回分值（API 2.5）
    q1 = data["questions"][0]
    assert set(q1) == {"q", "title", "dimension", "options"}
    assert set(q1["options"][0]) == {"key", "text"}
