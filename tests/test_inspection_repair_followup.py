"""C-09: 점검·수리 복수 요청을 한 번 확인하고 자동 예약 설정과 무관하게 사람에게 맡긴다."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.intake.contracts import CategoryDecision, Message
from app.intake.graph import OWNER_INTAKE_GUIDANCE, WORK_ESCALATION_REPLY
from app.intake.providers import ModelOutput
from app.intake.work_category_rules import (
    INSPECTION_REPAIR_QUESTION,
    inspection_repair_followup,
)
from app.main import create_app
from tests.bedrock_fakes import sdk_client, sdk_session
from tests.test_intake_graph import FakeProvider, payload, run


def message(content, *, sender="CUSTOMER", number=1):
    return Message(messageId=number, sender=sender, content=content, createdAt="2026-11-29")


def request(automatic, *, answer=None, symptom=True):
    messages = [message("점검이나 수리를 원해요")]
    if answer is not None:
        messages += [
            message(INSPECTION_REPAIR_QUESTION, sender="AI", number=2),
            message(answer, number=3),
        ]
    return payload(
        business={"activeWorkCategories": ["REPAIR"], "autoBookingEnabled": automatic},
        fields=[
            {
                "fieldKey": "symptom",
                "value": "난방이 안 돼요",
                "source": "CUSTOMER",
                "status": "CONFIRMED",
            }
        ]
        if symptom
        else [],
        messages=[m.model_dump() for m in messages],
        ask_counts={"work_category": 0} if answer is None else {"work_category": 1},
    )


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("model_category", [None, "REPAIR", "INSPECTION"])
def test_multiple_choices_get_the_requested_question_without_picking_one(automatic, model_category):
    req = request(automatic)
    before = deepcopy(req.model_dump())
    result = run(req, FakeProvider(work_category=model_category))
    assert result.workCategory.value is None
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.reply.content == INSPECTION_REPAIR_QUESTION
    assert req.model_dump() == before


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize(
    "answer",
    [
        "그렇다",
        "네",
        "네, 맞아요.",
        "판단하기 어려워요",
        "잘 모르겠어요",
        "점검이나 수리를 원해요",
        "수리는 잘 모르겠어요",
        "필요하면 수리해 주세요",
    ],
)
def test_agreement_or_uncertainty_hands_off_even_if_model_picks_repair(automatic, answer):
    req = request(automatic, answer=answer)
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.nextAction.targetFieldKeys == []
    assert "작업 판단" in result.nextAction.reason
    assert result.workCategory.value is None
    assert result.workCategory.status == "UNCONFIRMED"
    expected = WORK_ESCALATION_REPLY
    if not automatic:
        expected += f"\n\n{OWNER_INTAKE_GUIDANCE}"
    assert result.reply.content == expected


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize(
    "answer", ["그냥 수리만 받고 싶어요", "수리를 원해요", "수리요", "점검 말고 수리만 받고 싶어요"]
)
def test_clear_single_work_correction_uses_existing_booking_policy(automatic, answer):
    result = run(request(automatic, answer=answer), FakeProvider(work_category="REPAIR"))
    assert result.workCategory.value == "REPAIR"
    assert result.workCategory.status == "CONFIRMED"
    assert result.nextAction.action == ("CHECK_SCHEDULE" if automatic else "ESCALATE_TO_OWNER")


@pytest.mark.parametrize("answer", ["아니요", "점검이나 수리는 원하지 않아요", "무슨 뜻인가요?"])
def test_refusal_or_question_is_not_treated_as_agreement_or_bookable_work(answer):
    result = run(request(True, answer=answer), FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == (
        "ANSWER_SIDE_QUESTION" if answer == "무슨 뜻인가요?" else "ASK_MORE_INFO"
    )
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.reply.content != INSPECTION_REPAIR_QUESTION


def test_bare_yes_without_matching_question_does_not_handoff():
    req = payload(messages=[message("네").model_dump()])
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action != "ESCALATE_TO_OWNER"


def test_yes_to_another_question_does_not_accept_older_proposal():
    req = request(True, answer="난방이 안 돼요")
    req.messages += [message("사진도 있나요?", sender="AI", number=4), message("네", number=5)]
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.workCategory.status == "UNCONFIRMED"


def test_missing_symptom_is_collected_before_multiple_work_confirmation():
    req = request(True, symptom=False)
    first = run(req, FakeProvider(work_category="INSPECTION"))
    assert first.nextAction.targetFieldKeys == ["symptom"]
    req.messages += [
        message(first.reply.content, sender="AI", number=2),
        message("난방이 안 돼요", number=3),
    ]
    req.fields = request(True).fields
    second = run(req, FakeProvider(work_category="REPAIR"))
    assert second.reply.content == INSPECTION_REPAIR_QUESTION


@pytest.mark.parametrize("answer", [None, "네"])
def test_safety_overrides_confirmation_and_owner_agreement(answer):
    result = run(request(True, answer=answer), FakeProvider(safety=True))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.nextAction.ruleReason == "SAFETY"


def test_explicit_direct_contact_does_not_wait_for_work_confirmation():
    req = request(True)
    req.messages[0].content += ". 사장님과 직접 상담하고 싶어요."
    result = run(req, FakeProvider())
    assert result.intent == "ASK_OWNER"
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert "직접 연결" in result.nextAction.reason


def test_owner_agreement_does_not_wait_for_unnecessary_photo_analysis():
    req = request(True, answer="네")
    req.photos = payload(
        photos=[{"photoId": 56, "messageId": 3, "imageUrl": "https://example.org/photo.jpg"}]
    ).photos
    provider = FakeProvider()
    result = run(req, provider)
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert provider.image_calls == 0
    assert result.analyzedPhotoIds == []


@pytest.mark.parametrize("sender", ["AI", "OWNER"])
def test_only_customer_can_originate_multiple_work_request(sender):
    assert (
        inspection_repair_followup(
            [message("점검이나 수리를 원해요", sender=sender), message("네", number=2)]
        )
        is None
    )


@pytest.mark.parametrize(
    "text",
    [
        "점검을 원해요",
        "수리를 원해요",
        "점검이나 수리를 원하지 않아요",
        "점검 말고 수리를 원해요",
        "교체를 원해요",
    ],
)
def test_unrelated_single_or_denied_work_does_not_start_the_proposal(text):
    assert inspection_repair_followup([message(text)]) is None


@pytest.mark.parametrize("automatic", [False, True])
def test_fastapi_confirmation_then_yes_hands_off_without_a_second_model_call(
    monkeypatch, automatic
):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test-internal")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    sdk = sdk_client(ModelOutput(workCategory=CategoryDecision(value="REPAIR", status="CONFIRMED")))
    headers = {"X-Internal-Key": "unit-test-internal"}
    with (
        patch("boto3.session.Session", return_value=sdk_session(sdk)),
        TestClient(create_app()) as client,
    ):
        first = client.post(
            "/internal/v1/inquiries/analyze",
            headers=headers,
            json=request(automatic).model_dump(mode="json"),
        )
        assert first.status_code == 200
        first_result = first.json()["result"]
        assert first_result["reply"]["content"] == INSPECTION_REPAIR_QUESTION
        sdk.converse.assert_called_once()

        req = request(automatic, answer="그렇다")
        req.inputVersion += 1
        req.requestId = "confirmed-inspection-repair"
        second = client.post(
            "/internal/v1/inquiries/analyze", headers=headers, json=req.model_dump(mode="json")
        )
    assert second.status_code == 200
    result = second.json()["result"]
    assert result["nextAction"]["action"] == "ESCALATE_TO_OWNER"
    assert result["workCategory"] == {"value": None, "status": "UNCONFIRMED"}
    assert result["inputVersion"] == req.inputVersion
    assert result["requestId"] == req.requestId
    assert result["ruleVersion"] == "rules-ai05-v5"
    assert result["promptVersion"] == "intake-ai05-v7"
    assert result["usage"]["inputTokens"] == 0
    assert result["usage"]["outputTokens"] == 0
    sdk.converse.assert_called_once()
