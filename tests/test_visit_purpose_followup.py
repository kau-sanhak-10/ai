"""C-09·C-12: 방문 의사와 작업 확정·사람 확인 요청을 구분한다."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.intake.contracts import CategoryDecision, ExistingField, IntentEvidence, Message
from app.intake.intent_rules import normalize_customer_intent, requests_visit
from app.intake.providers import ModelOutput
from app.intake.work_category_rules import INSPECTION_SUGGESTION, VISIT_PURPOSE_QUESTION
from app.main import create_app
from simulate_ilro_multiturn import SimulatedSpring
from tests.bedrock_fakes import sdk_client, sdk_session
from tests.test_intake_graph import FakeProvider, payload, run


def visit_request(text, *, previous_question=None, automatic=True, symptom=True):
    messages = []
    if previous_question is not None:
        messages.append(
            Message(messageId=899, sender="AI", content=previous_question, createdAt="2026-12-13")
        )
    messages.append(Message(messageId=900, sender="CUSTOMER", content=text, createdAt="2026-12-13"))
    return payload(
        fields=[
            {
                "fieldKey": "symptom",
                "value": "난방이 안 나와요",
                "source": "CUSTOMER",
                "status": "CONFIRMED",
            }
        ]
        if symptom
        else [],
        messages=[m.model_dump() for m in messages],
        business={
            "activeWorkCategories": ["INSPECTION", "REPAIR"],
            "autoBookingEnabled": automatic,
        },
        ask_counts={"work_category": 0},
    )


@pytest.mark.parametrize("text", ["사장님 방문을 원해요", "사장님이 방문했으면 좋겠어요"])
@pytest.mark.parametrize("model_category", [None, "REPAIR", "INSPECTION"])
def test_visit_alone_asks_purpose_without_guessing_work_or_handoff(text, model_category):
    req = visit_request(text)
    before = deepcopy(req)
    result = run(req, FakeProvider(work_category=model_category))
    assert result.workCategory.value is None
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.reply.content == VISIT_PURPOSE_QUESTION
    assert req == before


@pytest.mark.parametrize(
    "text", ["방문은 원하지 않아요", "방문을 취소해 주세요", "어제 방문했어요"]
)
def test_denied_cancelled_or_past_visit_does_not_get_visit_acknowledgement(text):
    assert not requests_visit(text)
    result = run(visit_request(text), FakeProvider(work_category=None))
    assert result.reply.content != VISIT_PURPOSE_QUESTION


@pytest.mark.parametrize(
    "text",
    [
        "잘 모르겠으니 와서 봐주세요",
        "모델명은 모르겠어요. 작업도 잘 모르겠으니 와서 봐주세요",
        "모델명은 잘 모르겠고 수리인지 교체인지도 모르겠으니 사장님이 봐주세요",
    ],
)
@pytest.mark.parametrize("automatic", [True, False])
def test_uncertain_answer_to_visit_purpose_hands_off(text, automatic):
    # 사진 안내가 앞에 붙어도 직전 방문 목적 질문을 알아본다.
    req = visit_request(
        text,
        previous_question="사진 일부를 읽지 못했어요.\n\n" + VISIT_PURPOSE_QUESTION,
        automatic=automatic,
    )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.workCategory.status == "UNCONFIRMED"


@pytest.mark.parametrize("text", ["잘 모르겠어요", "몰라요"])
@pytest.mark.parametrize("automatic", [True, False])
def test_plain_unknown_answer_to_visit_purpose_gets_inspection_suggestion(text, automatic):
    req = visit_request(
        text,
        previous_question="사진 일부를 읽지 못했어요.\n\n" + VISIT_PURPOSE_QUESTION,
        automatic=automatic,
    )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.reply.content == INSPECTION_SUGGESTION


def test_delegating_visit_judgment_without_named_owner_still_requests_a_person():
    assert (
        normalize_customer_intent("ANSWER", "잘 모르겠으니 와서 봐주세요", has_observations=False)
        == "ASK_OWNER"
    )


@pytest.mark.parametrize("text", ["사장님 방문을 원해요", "사장님이 방문했으면 좋겠어요"])
def test_model_cannot_turn_plain_visit_into_direct_consultation(text):
    assert (
        normalize_customer_intent(
            "ASK_OWNER",
            text,
            has_observations=False,
            evidence=IntentEvidence(messageId=900, observedText=text),
            message_id=900,
        )
        == "OTHER"
    )


@pytest.mark.parametrize(
    "text", ["아니요", "방문을 취소해 주세요", "잘 모르겠지만 방문은 취소할게요", "무슨 뜻인가요?"]
)
def test_refusal_cancellation_or_side_question_does_not_confirm_work(text):
    result = run(
        visit_request(text, previous_question=VISIT_PURPOSE_QUESTION),
        FakeProvider(work_category="REPAIR"),
    )
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.action not in {"CHECK_SCHEDULE", "ESCALATE_TO_OWNER"}


def test_direct_consultation_still_has_priority_over_visit_clarification():
    result = run(
        visit_request("사장님과 직접 상담하고 싶어요", previous_question=VISIT_PURPOSE_QUESTION),
        FakeProvider(work_category=None),
    )
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.intent == "ASK_OWNER"


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize(
    "answer,category",
    [
        ("수리요", "REPAIR"),
        ("점검을 원해요", "INSPECTION"),
        ("난방 수리 방문을 요청합니다.", "REPAIR"),
        ("점검 방문을 요청합니다.", "INSPECTION"),
    ],
)
def test_explicit_work_answer_uses_existing_booking_checks(automatic, answer, category):
    result = run(
        visit_request(answer, previous_question=VISIT_PURPOSE_QUESTION, automatic=automatic),
        FakeProvider(work_category=category),
    )
    assert result.workCategory.value == category
    assert result.workCategory.status == "CONFIRMED"
    assert result.nextAction.action == ("CHECK_SCHEDULE" if automatic else "ESCALATE_TO_OWNER")


def test_bare_yes_does_not_select_one_of_two_work_options():
    result = run(
        visit_request("네", previous_question=VISIT_PURPOSE_QUESTION),
        FakeProvider(work_category="REPAIR"),
    )
    assert result.workCategory.value is None
    assert result.nextAction.targetFieldKeys == ["work_category"]


def test_visit_repetition_stops_at_existing_work_question_limit():
    req = visit_request("사장님 방문을 원해요")
    req.askCounts["work_category"] = 2
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.nextAction.ruleReason == "LOW_CONFIDENCE"


def test_visit_does_not_bypass_missing_symptom_or_safety():
    req = visit_request("방문을 원해요", symptom=False)
    missing = run(req, FakeProvider(work_category=None))
    assert missing.nextAction.targetFieldKeys == ["symptom"]
    safe = run(visit_request("방문을 원해요"), FakeProvider(safety=True, work_category=None))
    assert safe.nextAction.action == "ESCALATE_TO_OWNER"
    assert safe.nextAction.ruleReason == "SAFETY"


def test_confirmed_earlier_work_is_reused_when_customer_asks_for_visit():
    req = visit_request("사장님 방문을 원해요")
    req.messages.insert(
        0,
        Message(messageId=898, sender="CUSTOMER", content="수리를 원해요", createdAt="2026-12-13"),
    )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "CHECK_SCHEDULE"


@pytest.mark.parametrize("followup", ["내일 수리 와주실 수 있나요?", "내일 수리 방문 가능한가요?"])
def test_scheduling_question_preserves_work_confirmed_in_previous_turn(followup):
    db = SimulatedSpring(
        fields={
            "symptom": ExistingField(
                fieldKey="symptom", value="난방이 안 나와요", source="CUSTOMER", status="CONFIRMED"
            )
        }
    )
    db.add_customer_message("수리를 원해요")
    first = run(db.make_request(), FakeProvider(work_category="REPAIR"))
    assert first.nextAction.action == "CHECK_SCHEDULE"
    assert db.apply_result(first) == "APPLIED"
    db.add_customer_message(followup)
    second = run(db.make_request(), FakeProvider(work_category="REPAIR"))
    assert second.workCategory.value == "REPAIR"
    assert second.workCategory.status == "CONFIRMED"
    assert second.nextAction.action == "CHECK_SCHEDULE"
    assert second.reply.content != VISIT_PURPOSE_QUESTION


@pytest.mark.parametrize(
    "followup",
    [
        "수리 방문은 원하지 않아요. 방문 점검이나 교체를 원해요",
        "수리 방문은 취소할게요. 방문만 원해요",
        "수리인지 점검인지 모르겠어요. 방문을 원해요",
        "누수 수리나 점검 방문을 원해요",
    ],
)
def test_older_work_request_does_not_override_latest_unresolved_work(followup):
    req = visit_request(followup)
    req.messages.insert(
        0,
        Message(messageId=898, sender="CUSTOMER", content="수리를 원해요", createdAt="2026-12-14"),
    )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.action != "CHECK_SCHEDULE"


def test_visit_purpose_and_repair_selection_across_saved_turns():
    db = SimulatedSpring(
        fields={
            "symptom": ExistingField(
                fieldKey="symptom", value="난방이 안 나와요", source="CUSTOMER", status="CONFIRMED"
            )
        }
    )
    db.add_customer_message("사장님 방문을 원해요")
    first = run(db.make_request(), FakeProvider(work_category=None))
    assert first.reply.content == VISIT_PURPOSE_QUESTION
    assert db.apply_result(first) == "APPLIED"
    db.add_customer_message("수리요")
    second = run(db.make_request(), FakeProvider(work_category="REPAIR"))
    assert second.nextAction.action == "CHECK_SCHEDULE"
    assert db.apply_result(second) == "APPLIED"
    assert db.fields["symptom"].value == "난방이 안 나와요"


def test_fastapi_uses_visit_purpose_reply_when_model_guesses_a_work_category(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test-internal")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    sdk = sdk_client(ModelOutput(workCategory=CategoryDecision(value="REPAIR", status="CONFIRMED")))
    with patch("boto3.session.Session", return_value=sdk_session(sdk)):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            headers={"X-Internal-Key": "unit-test-internal"},
            json=visit_request("사장님이 방문했으면 좋겠어요").model_dump(mode="json"),
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["reply"]["content"] == VISIT_PURPOSE_QUESTION
    assert result["nextAction"]["targetFieldKeys"] == ["work_category"]
    assert result["workCategory"] == {"value": None, "status": "UNCONFIRMED"}
    sdk.converse.assert_called_once()


@pytest.mark.parametrize("previous_question", [None, VISIT_PURPOSE_QUESTION])
@pytest.mark.parametrize(
    "text",
    [
        "모델명은 잘 모르겠어요. 와서 점검해주세요.",
        "제조사는 모르겠지만 사장님이 와서 점검해주세요.",
        "와서 수리해주세요. 오류코드는 잘 모르겠어요.",
        "모델명은 잘 모르겠지만 수리하러 와주세요.",
    ],
)
def test_unknown_product_information_does_not_delegate_confirmed_work(previous_question, text):
    category = "REPAIR" if "수리" in text else "INSPECTION"
    assert (
        normalize_customer_intent(
            "ASK_OWNER",
            text,
            has_observations=True,
            evidence=IntentEvidence(messageId=900, observedText=text),
            message_id=900,
        )
        == "ANSWER"
    )
    result = run(
        visit_request(text, previous_question=previous_question),
        FakeProvider(work_category=category),
    )
    assert result.workCategory.value == category
    assert result.nextAction.action == "CHECK_SCHEDULE"


@pytest.mark.parametrize("person", ["", "사장님이 "])
def test_cancelled_visit_delegation_does_not_request_owner(person):
    text = f"잘 모르겠으니 {person}와서 봐주시는 건 취소해 주세요"
    assert not requests_visit(text)
    assert (
        normalize_customer_intent(
            "ASK_OWNER",
            text,
            has_observations=False,
            evidence=IntentEvidence(messageId=900, observedText=text),
            message_id=900,
        )
        == "OTHER"
    )
    result = run(visit_request(text), FakeProvider(work_category=None))
    assert result.nextAction.action == "ASK_MORE_INFO"


def test_separate_owner_contact_request_survives_cancelled_visit():
    text = "잘 모르겠으니 와서 봐주시는 건 취소해 주세요. 대신 사장님과 통화하고 싶어요."
    result = run(visit_request(text), FakeProvider(work_category=None))
    assert result.intent == "ASK_OWNER"
    assert result.nextAction.action == "ESCALATE_TO_OWNER"


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("previous_question", [None, VISIT_PURPOSE_QUESTION])
@pytest.mark.parametrize(
    "text,category",
    [
        ("수리하러 와주세요", "REPAIR"),
        ("점검하러 와주세요", "INSPECTION"),
        ("배관에서 물이 새서 누수 수리 방문을 요청합니다.", "LEAK"),
    ],
)
def test_clear_visit_work_preserves_category_and_booking_checks(
    automatic, previous_question, text, category
):
    req = visit_request(text, previous_question=previous_question, automatic=automatic)
    req.business.activeWorkCategories.append("LEAK")
    result = run(req, FakeProvider(work_category=category))
    assert result.workCategory.value == category
    assert result.workCategory.status == "CONFIRMED"
    assert result.nextAction.action == ("CHECK_SCHEDULE" if automatic else "ESCALATE_TO_OWNER")


@pytest.mark.parametrize(
    "text",
    [
        "수리하러 와주지 마세요",
        "수리를 원하지 않아요. 방문만 원해요",
        "누수 수리나 점검을 원해요",
        "수리를 해야 하는지는 모르겠어요. 와주세요",
    ],
)
def test_refusals_and_multiple_choices_remain_unconfirmed(text):
    result = run(
        visit_request(text, previous_question=VISIT_PURPOSE_QUESTION),
        FakeProvider(work_category="REPAIR"),
    )
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.action != "CHECK_SCHEDULE"


def test_api_extracts_work_despite_missing_model_name(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test-internal")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    sdk = sdk_client(
        ModelOutput(workCategory=CategoryDecision(value="INSPECTION", status="CONFIRMED"))
    )
    with patch("boto3.session.Session", return_value=sdk_session(sdk)):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            headers={"X-Internal-Key": "unit-test-internal"},
            json=visit_request("모델명은 잘 모르겠어요. 와서 점검해주세요.").model_dump(
                mode="json"
            ),
        )
    assert response.status_code == 200
    assert response.json()["result"]["nextAction"]["action"] == "CHECK_SCHEDULE"
    sdk.converse.assert_called_once()
