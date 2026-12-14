"""C-07·C-09: 무관한 답변을 안내하되 접수 문맥과 보완 횟수를 보존한다."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.intake.contracts import ExistingField, IntentEvidence, Message, Photo
from app.intake.graph import SCHEDULE_READY_REPLY, SCHEDULE_REPEAT_REPLY, effective_fields
from app.intake.off_topic_rules import OFF_TOPIC_REASON, OFF_TOPIC_REPLY, is_off_topic
from app.intake.providers import ModelOutput
from app.intake.unclear_rules import GENERAL_REASK
from app.intake.work_category_rules import (
    INSPECTION_REPAIR_QUESTION,
    INSPECTION_SUGGESTION,
    WORK_CATEGORY_QUESTION,
    inspection_repair_followup,
)
from app.main import create_app
from simulate_ilro_multiturn import SimulatedSpring
from tests.bedrock_fakes import sdk_client, sdk_session
from tests.test_chat_flow_unclear_and_suggestion import chat
from tests.test_intake_graph import FakeProvider, run


class OffTopicProvider(FakeProvider):
    def __init__(self, evidence, **kwargs):
        super().__init__(**kwargs)
        self.evidence = evidence

    def extract_message(self, messages):
        raw = super().extract_message(messages)
        return raw.model_copy(update={"offTopicEvidence": self.evidence})


def evidence_for(req):
    latest = next(m for m in reversed(req.messages) if m.sender == "CUSTOMER")
    return IntentEvidence(messageId=latest.messageId, observedText=latest.content)


@pytest.mark.parametrize(
    "text",
    ["똥", "넌 이름이 뭐냐", "피자 추천해줘", "오늘 주식 뭐 살까?", "저녁 메뉴는 모르겠어요"],
)
@pytest.mark.parametrize("count", [0, 1, 2])
def test_off_topic_redirects_without_consuming_followups_or_handoff(text, count):
    req = chat(
        ("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", text), ask_counts={"work_category": count}
    )
    result = run(req, OffTopicProvider(evidence_for(req), work_category=None))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.reason == OFF_TOPIC_REASON
    assert result.nextAction.targetFieldKeys == []
    assert result.reply.content == f"{OFF_TOPIC_REPLY}\n\n{WORK_CATEGORY_QUESTION}"
    effective = effective_fields(
        {"request": req, "facts": result.facts, "conflicts": result.conflicts}
    )
    assert effective["symptom"] == "난방이 안 돼요"
    assert "offTopicEvidence" not in result.model_dump()


def test_repeated_off_topic_turns_preserve_saved_counts_and_original_question():
    db = SimulatedSpring(
        fields={
            "symptom": ExistingField(
                fieldKey="symptom", value="난방이 안 돼요", source="CUSTOMER", status="CONFIRMED"
            )
        },
        ask_counts={"work_category": 0},
    )
    db.messages.append(
        Message(messageId=1, sender="AI", content=WORK_CATEGORY_QUESTION, createdAt="2026-12-15")
    )
    for text in ("똥", "넌 이름이 뭐냐", "피자 추천해줘"):
        db.add_customer_message(text)
        req = db.make_request()
        result = run(req, OffTopicProvider(evidence_for(req), work_category=None))
        assert result.reply.content == f"{OFF_TOPIC_REPLY}\n\n{WORK_CATEGORY_QUESTION}"
        assert db.apply_result(result) == "APPLIED"
        assert db.ask_counts == {"work_category": 0}
        assert db.fields["symptom"].value == "난방이 안 돼요"


@pytest.mark.parametrize("question", [INSPECTION_SUGGESTION, WORK_CATEGORY_QUESTION])
def test_answer_after_redirect_returns_to_the_pending_work_question(question):
    req = chat(("AI", question), ("CUSTOMER", "피자 추천해줘"))
    result = run(req, OffTopicProvider(evidence_for(req), work_category=None))
    req.messages.extend(
        [
            Message(
                messageId=102, sender="AI", content=result.reply.content, createdAt="2026-12-15"
            ),
            Message(messageId=103, sender="CUSTOMER", content="네", createdAt="2026-12-15"),
        ]
    )
    continued = run(req, FakeProvider(work_category=None))
    if question == INSPECTION_SUGGESTION:
        assert continued.workCategory.value == "INSPECTION"
        assert continued.workCategory.status == "CONFIRMED"
        assert continued.nextAction.action == "CHECK_SCHEDULE"
    else:
        assert continued.nextAction.targetFieldKeys == ["work_category"]
    assert OFF_TOPIC_REPLY not in continued.reply.content


@pytest.mark.parametrize(
    "text",
    [
        "네",
        "몰라요",
        "잘 모르겠는데요",
        "내일 오후",
        "어제부터요",
        "난방이 안돼요",
        "화면이 안나와요",
        "ㅇㅇ",
        "03",
    ],
)
def test_contextual_replies_are_not_blocked_even_if_model_misclassifies_them(text):
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", text))
    provider = OffTopicProvider(evidence_for(req), work_category=None)
    assert not is_off_topic(req, provider.extract_message(req.messages))


@pytest.mark.parametrize(
    "text, category",
    [
        ("수리요", "REPAIR"),
        ("점검을 원해요", "INSPECTION"),
        ("피자도 좋지만 보일러 수리해주세요", "REPAIR"),
    ],
)
def test_confirmed_work_request_is_processed_even_with_an_off_topic_prediction(text, category):
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", text))
    result = run(req, OffTopicProvider(evidence_for(req), work_category=category))
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.workCategory.value == category
    assert result.nextAction.reason != OFF_TOPIC_REASON


@pytest.mark.parametrize("case", ["missing", "old_message", "partial", "invented"])
def test_only_evidence_for_the_entire_latest_message_can_trigger_redirect(case):
    text = "저녁 메뉴로 피자 추천해줘"
    req = chat(
        ("CUSTOMER", text),
        ("AI", WORK_CATEGORY_QUESTION),
        ("CUSTOMER", text),
    )
    evidence = {
        "missing": None,
        "old_message": IntentEvidence(messageId=100, observedText=text),
        "partial": IntentEvidence(messageId=102, observedText="피자 추천해줘"),
        "invented": IntentEvidence(messageId=102, observedText="없는 원문"),
    }[case]
    valid = run(req, OffTopicProvider(evidence_for(req), work_category=None))
    assert valid.nextAction.reason == OFF_TOPIC_REASON
    assert valid.reply.content == f"{OFF_TOPIC_REPLY}\n\n{WORK_CATEGORY_QUESTION}"
    result = run(req, OffTopicProvider(evidence, work_category=None))
    assert result.nextAction.reason != OFF_TOPIC_REASON


def test_mixed_symptom_message_is_not_redirected_even_with_full_matching_evidence():
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "난방은 안 되고 피자 추천해줘"))
    result = run(req, OffTopicProvider(evidence_for(req), work_category=None))
    assert result.nextAction.reason != OFF_TOPIC_REASON
    assert OFF_TOPIC_REPLY not in result.reply.content


@pytest.mark.parametrize(
    "schedule_reply",
    [
        SCHEDULE_READY_REPLY,
        SCHEDULE_REPEAT_REPLY,
        "접수된 정보를 바탕으로 방문 가능한 시간을 확인해 주세요.",
    ],
)
@pytest.mark.parametrize("photo_prefix", ["", "사진의 제품 라벨 일부를 읽지 못했어요.\n\n"])
@pytest.mark.parametrize("answer", ["뭐요", "내일 오후"])
def test_redirected_schedule_guidance_stays_in_schedule_flow(schedule_reply, photo_prefix, answer):
    req = chat(
        ("CUSTOMER", "수리를 원해요"),
        ("AI", photo_prefix + schedule_reply),
        ("CUSTOMER", "피자 추천해줘"),
    )
    for unrelated in ("피자 추천해줘", "넌 이름이 뭐냐"):
        req.messages[-1].content = unrelated
        redirected = run(req, OffTopicProvider(evidence_for(req), work_category="REPAIR"))
        assert redirected.nextAction.reason == OFF_TOPIC_REASON
        assert redirected.reply.content == f"{OFF_TOPIC_REPLY}\n\n{schedule_reply}"
        last_id = req.messages[-1].messageId
        req.messages.extend(
            [
                Message(
                    messageId=last_id + 1,
                    sender="AI",
                    content=redirected.reply.content,
                    createdAt="2026-12-15",
                ),
                Message(
                    messageId=last_id + 2, sender="CUSTOMER", content=answer, createdAt="2026-12-15"
                ),
            ]
        )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content == SCHEDULE_REPEAT_REPLY


@pytest.mark.parametrize(
    "answer, category, action",
    [
        ("네", "REPAIR", "ESCALATE_TO_OWNER"),
        ("수리요", "REPAIR", "CHECK_SCHEDULE"),
        ("점검요", "INSPECTION", "CHECK_SCHEDULE"),
    ],
)
def test_redirected_inspection_repair_question_keeps_agreement_and_corrections(
    answer, category, action
):
    req = chat(
        ("CUSTOMER", "점검이나 수리를 원해요"),
        ("AI", INSPECTION_REPAIR_QUESTION),
        ("CUSTOMER", "피자 추천해줘"),
    )
    redirected = run(req, OffTopicProvider(evidence_for(req), work_category=None))
    assert redirected.reply.content == f"{OFF_TOPIC_REPLY}\n\n{INSPECTION_REPAIR_QUESTION}"
    req.messages.extend(
        [
            Message(
                messageId=103, sender="AI", content=redirected.reply.content, createdAt="2026-12-15"
            ),
            Message(messageId=104, sender="CUSTOMER", content=answer, createdAt="2026-12-15"),
        ]
    )
    result = run(req, FakeProvider(work_category=category))
    assert result.nextAction.action == action
    if action == "CHECK_SCHEDULE":
        assert result.workCategory.value == category
    else:
        assert result.workCategory.status == "UNCONFIRMED"
        assert inspection_repair_followup(req.messages) == "OWNER_CHECK"


def test_earlier_redirected_inspection_repair_question_is_not_asked_again():
    req = chat(
        ("CUSTOMER", "점검이나 수리를 원해요"),
        ("AI", f"{OFF_TOPIC_REPLY}\n\n{INSPECTION_REPAIR_QUESTION}"),
        ("CUSTOMER", "네"),
        ("AI", "제품 사진도 있나요?"),
        ("CUSTOMER", "아니요"),
    )
    assert inspection_repair_followup(req.messages) == "UNRESOLVED"


def test_new_photo_is_processed_instead_of_redirecting_based_on_its_caption():
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "이름이 뭐야?"))
    req.photos = [Photo(photoId=56, messageId=101, imageUrl="https://example.org/photo.jpg")]
    provider = OffTopicProvider(evidence_for(req), work_category=None)
    result = run(req, provider)
    assert provider.image_calls == 1
    assert result.analyzedPhotoIds == [56]
    assert result.nextAction.reason != OFF_TOPIC_REASON


@pytest.mark.parametrize("text", ["가스 냄새가 나요", "사장님과 통화하고 싶어요", "전화 주세요"])
def test_safety_and_explicit_contact_requests_take_priority_over_off_topic_prediction(text):
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", text))
    result = run(req, OffTopicProvider(evidence_for(req), work_category=None))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert OFF_TOPIC_REPLY not in result.reply.content


def test_first_off_topic_message_uses_a_symptom_question_without_repeating_the_greeting():
    req = chat(("AI", "안녕하세요! 현재 어떤 불편이 있으신가요?"), ("CUSTOMER", "피자 추천해줘"))
    result = run(req, OffTopicProvider(evidence_for(req), work_category=None))
    assert result.reply.content == f"{OFF_TOPIC_REPLY}\n\n{GENERAL_REASK}"


def test_bedrock_internal_evidence_routes_the_api_reply_without_changing_external_fields(
    monkeypatch,
):
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "넌 이름이 뭐냐"))
    client = sdk_client(ModelOutput(intent="OTHER", offTopicEvidence=evidence_for(req)))
    with patch("boto3.session.Session", return_value=sdk_session(client)):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "unit-test"},
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["nextAction"]["targetFieldKeys"] == []
    assert result["reply"]["content"] == f"{OFF_TOPIC_REPLY}\n\n{WORK_CATEGORY_QUESTION}"
    assert "offTopicEvidence" not in result
    assert result["intentEvidence"] is None
    assert client.converse.call_count == 1
