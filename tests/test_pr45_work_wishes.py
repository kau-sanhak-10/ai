"""PR #45 후속 3개 스레드: 부정·조건부·문장 경계·작업 대상 바인딩을 검증한다."""

import pytest

from app.intake.contracts import CategoryDecision
from app.intake.work_category_rules import (
    INSPECTION_REPAIR_QUESTION,
    inspection_repair_followup,
    normalize_work_category,
)
from tests.test_intake_graph import FakeProvider, run
from tests.test_visit_purpose_followup import visit_request


@pytest.mark.parametrize("work,category", [("수리", "REPAIR"), ("점검", "INSPECTION")])
@pytest.mark.parametrize("verb", ["하고", "받고"])
@pytest.mark.parametrize("denial", ["싶다는 건 아니에요", "싶은 것은 아닙니다"])
def test_negated_work_wish_does_not_take_the_single_work_shortcut(work, category, verb, denial):
    text = f"{work}{verb} {denial}"
    req = visit_request(text, previous_question=INSPECTION_REPAIR_QUESTION)
    assert inspection_repair_followup(req.messages) == "UNRESOLVED"
    result = run(req, FakeProvider(work_category=category))
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.action != "CHECK_SCHEDULE"
    normalized = normalize_work_category(
        CategoryDecision(value=category, status="CONFIRMED"), [req.messages[-1]]
    )
    assert normalized.status == "UNCONFIRMED"


@pytest.mark.parametrize("work,category", [("수리", "REPAIR"), ("점검", "INSPECTION")])
@pytest.mark.parametrize("verb", ["하고", "받고"])
def test_complete_affirmative_wish_still_selects_one_work(work, category, verb):
    req = visit_request(f"{work}{verb} 싶어요", previous_question=INSPECTION_REPAIR_QUESTION)
    result = run(req, FakeProvider(work_category=None))
    assert result.workCategory.value == category
    assert result.workCategory.status == "CONFIRMED"
    assert result.nextAction.action == "CHECK_SCHEDULE"


@pytest.mark.parametrize(
    "text",
    [
        "온수가 끊기면 수리하고 싶어요",
        "온수가 안 나올 때 수리하고 싶어요",
        "온수가 안될 때 점검받고 싶어요",
        "난방이 멈추면 수리받고 싶어요",
        "조절기 화면이 꺼지면 점검하고 싶어요",
        "온수가 차가워질 경우 수리하고 싶어요",
        "온수가 끊기면, 보일러 수리하고 싶어요",
        "온수가 안 나올 때, 보일러 점검받고 싶어요",
    ],
)
def test_other_conditional_endings_do_not_fill_the_missing_work_category(text):
    req = visit_request(text)
    result = run(req, FakeProvider(work_category=None))
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["work_category"]


@pytest.mark.parametrize("separator", [",", "，", ";", "；", ".", "。", "\n"])
def test_affirmative_separator_after_pipe_noise_does_not_hide_the_work_wish(separator):
    text = f"파이프에서 이상한 소리가 나요{separator} 수리하고 싶어요"
    result = run(visit_request(text), FakeProvider(work_category=None))
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "CHECK_SCHEDULE"


@pytest.mark.parametrize(
    "prefix",
    [
        "파이프에서 이상한 소리가 나요?",
        "파이프에서 이상한 소리가 나요？",
        "'파이프에서 이상한 소리가 나요'",
        "“파이프에서 이상한 소리가 나요”",
    ],
)
def test_question_and_quote_markers_are_not_trimmed_into_an_asserted_symptom(prefix):
    result = run(visit_request(f"{prefix}, 수리하고 싶어요"), FakeProvider(work_category=None))
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.action != "CHECK_SCHEDULE"


@pytest.mark.parametrize("equipment", ["엘리베이터", "정수기"])
@pytest.mark.parametrize("symptom", ["보일러에서 온수가 안나와요. ", "보일러에서 온수가 안나와서 "])
def test_unlisted_equipment_wish_does_not_borrow_an_earlier_boiler_symptom(equipment, symptom):
    text = f"{symptom}{equipment}도 수리하고 싶어요"
    result = run(visit_request(text), FakeProvider(work_category=None))
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.targetFieldKeys == ["work_category"]


@pytest.mark.parametrize(
    "text",
    [
        "온수가 안 나와서 수리하고 싶어요",
        "보일러에서 온수가 안나와요. 보일러 수리하고 싶어요",
        "보일러에서 온수가 안나와요. 수리하고 싶어요",
        "조절기 화면이 안나와서 수리하고 싶어요",
        "보일러 전원이 안 들어와서 점검하고 싶어요",
    ],
)
def test_unconditional_wish_with_its_own_boiler_support_is_kept(text):
    result = run(visit_request(text), FakeProvider(work_category=None))
    assert result.workCategory.value == ("INSPECTION" if "점검" in text else "REPAIR")
    assert result.nextAction.action == "CHECK_SCHEDULE"
