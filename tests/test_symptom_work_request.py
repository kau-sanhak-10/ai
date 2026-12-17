"""C-07·C-09: 한 문장에 담긴 증상과 명시적 작업 희망을 함께 처리한다."""

import pytest

from app.intake.contracts import CategoryDecision, ExistingField, Photo
from app.intake.graph import HEATING_QUESTION
from app.intake.intent_rules import requests_visit
from app.intake.work_category_rules import VISIT_PURPOSE_QUESTION, normalize_work_category
from tests.test_chat_flow_unclear_and_suggestion import GREETING, chat
from tests.test_intake_graph import FakeProvider, run


def repair_request(text="온수가 안나와서 수리하고 싶어요", *, automatic=True):
    req = chat(
        ("AI", GREETING),
        ("CUSTOMER", "방이 좀 추워요"),
        ("AI", HEATING_QUESTION),
        ("CUSTOMER", text),
        automatic=automatic,
        ask_counts={"symptom": 0},
    )
    req.fields = [
        ExistingField(
            fieldKey="symptom",
            value="방이 좀 추워요",
            source="CUSTOMER",
            status="UNCONFIRMED",
            unconfirmedReason="NOT_PROVIDED",
            messageId=101,
        )
    ]
    return req


def hot_water_provider(category=None, *, image_facts=None):
    return FakeProvider(
        work_category=category,
        text_facts=[
            dict(
                fieldKey="symptom",
                value="온수가 안나와요",
                source="CUSTOMER",
                evidence={"messageId": 103},
            )
        ],
        image_facts=image_facts,
    )


@pytest.mark.parametrize("model_category", [None, "REPAIR"])
def test_symptom_with_repair_wish_does_not_repeat_work_question(model_category):
    result = run(repair_request(), hot_water_provider(model_category))
    assert result.workCategory.value == "REPAIR"
    assert result.workCategory.status == "CONFIRMED"
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.nextAction.targetFieldKeys == []
    assert VISIT_PURPOSE_QUESTION not in result.reply.content


@pytest.mark.parametrize(
    "text",
    [
        "온수가 안나와서 수리하고 싶어요",
        "물이 안 나와서 수리받고 싶어요",
        "조절기 전원이 안 들어와서 수리하고 싶어요",
    ],
)
def test_failure_connective_is_not_a_visit_request(text):
    assert not requests_visit(text)


@pytest.mark.parametrize("text", ["와서 수리해주세요", "사장님 방문을 원해요", "와서 봐주세요"])
def test_actual_visit_requests_are_still_recognized(text):
    assert requests_visit(text)


@pytest.mark.parametrize("model_category", [None, "REPAIR"])
def test_symptom_work_and_photo_are_processed_in_one_turn(model_category):
    req = repair_request()
    req.photos = [Photo(photoId=56, messageId=103, imageUrl="https://example.org/controller.jpg")]
    result = run(
        req,
        hot_water_provider(
            model_category,
            image_facts=[
                dict(
                    fieldKey="controller_model",
                    value="DR-240N",
                    source="PHOTO",
                    evidence={"photoId": 56},
                )
            ],
        ),
    )
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert "DR-240N" in result.reply.content
    assert VISIT_PURPOSE_QUESTION not in result.reply.content


@pytest.mark.parametrize(
    "text,expected",
    [
        ("수리하고 싶어요", "REPAIR"),
        ("수리 받고 싶어요", "REPAIR"),
        ("점검받고 싶어요", "INSPECTION"),
        ("온수가 안 나와서 점검하고 싶어요", "INSPECTION"),
        ("조절기 화면이 안 나와서 수리하고 싶어요", "REPAIR"),
    ],
)
def test_current_single_work_wish_can_fill_a_missing_model_category(text, expected):
    req = repair_request(text)
    category = normalize_work_category(
        CategoryDecision(value=None, status="UNCONFIRMED"), req.messages
    )
    assert category.value == expected
    assert category.status == "CONFIRMED"


@pytest.mark.parametrize(
    "text",
    [
        "수리하고 싶지 않아요",
        "수리하고 싶었어요",
        "수리하고 싶은지 모르겠어요",
        "온수가 안 나오면 수리하고 싶어요",
        "필요하면 수리받고 싶어요",
        "수리나 점검을 받고 싶어요",
        "수리하고 싶어요라는 예문이에요",
        "친구가 수리하고 싶어요",
        "수리하고 싶어요?",
        "수리비가 얼마예요?",
        "교체하고 싶어요",
    ],
)
def test_uncertain_past_conditional_or_quoted_wishes_do_not_fill_category(text):
    req = repair_request(text)
    category = normalize_work_category(
        CategoryDecision(value=None, status="UNCONFIRMED"), req.messages
    )
    assert category.status == "UNCONFIRMED"


def test_explicit_work_does_not_bypass_auto_booking_disabled():
    result = run(repair_request(automatic=False), hot_water_provider())
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "ESCALATE_TO_OWNER"


def test_work_wish_does_not_supply_a_missing_symptom():
    result = run(repair_request("수리하고 싶어요"), FakeProvider(work_category=None))
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["symptom"]


def test_symptom_work_wish_and_cost_question_keep_explicit_selection():
    req = repair_request("온수가 안나와서 수리하고 싶어요, 비용은 얼마예요?")
    result = run(req, hot_water_provider())
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert "정확한 비용" in result.reply.content


def test_explicit_work_does_not_bypass_safety_handoff():
    provider = hot_water_provider()
    provider.safety = True
    result = run(repair_request(), provider)
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.nextAction.ruleReason == "SAFETY"
