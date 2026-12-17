"""C-07: 난방 확인 질문의 선택적 사진 안내와 기존 대화의 후속 답변을 보존한다."""

import pytest

from app.intake.cost_rules import COST_REPLY
from app.intake.off_topic_rules import OFF_TOPIC_REPLY
from app.intake.unclear_rules import UNCLEAR_REPLY_PREFIX
from tests.test_chat_flow_unclear_and_suggestion import GREETING, chat
from tests.test_intake_graph import FakeProvider, run
from tests.test_off_topic_followup import OffTopicProvider, evidence_for

LEGACY_QUESTION = "방이 따뜻해지지 않는군요. 난방만 안 되나요, 아니면 온수도 안 나오나요?"
PHOTO_REQUEST = (
    "조절기 표시창이나 보일러 라벨 사진이 있으면 +로 함께 보내 주세요. 사진 없이도 괜찮아요."
)
EXPECTED_QUESTION = f"{LEGACY_QUESTION}\n{PHOTO_REQUEST}"
STORED_QUESTIONS = [
    LEGACY_QUESTION,
    EXPECTED_QUESTION,
    f"{LEGACY_QUESTION}\n\n{PHOTO_REQUEST}",
    f"{OFF_TOPIC_REPLY}\n\n{EXPECTED_QUESTION}",
]


def test_cold_room_after_off_topic_reply_includes_optional_photo_request():
    req = chat(("AI", GREETING), ("CUSTOMER", "똥"))
    req.fields = []
    redirected = run(req, OffTopicProvider(evidence_for(req), work_category=None))

    turns = [
        ("AI", GREETING),
        ("CUSTOMER", "똥"),
        ("AI", redirected.reply.content),
        ("CUSTOMER", "방이 좀 추워요"),
    ]
    req = chat(*turns)
    req.fields = []
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.targetFieldKeys == ["symptom"]
    assert result.reply.content == EXPECTED_QUESTION

    for text in ("똥", "피자 추천해줘"):
        turns.extend([("AI", result.reply.content), ("CUSTOMER", text)])
        req = chat(*turns, ask_counts={"symptom": 0})
        req.fields = []
        result = run(req, OffTopicProvider(evidence_for(req), work_category=None))
        assert result.nextAction.action == "ASK_MORE_INFO"
        assert result.nextAction.targetFieldKeys == []
        assert result.reply.content == f"{OFF_TOPIC_REPLY}\n\n{EXPECTED_QUESTION}"


@pytest.mark.parametrize("previous", STORED_QUESTIONS)
@pytest.mark.parametrize("answer", ["난방만요", "둘 다요"])
def test_heating_answer_without_photos_advances_to_work_question(previous, answer):
    req = chat(("AI", previous), ("CUSTOMER", answer), ask_counts={"symptom": 0})
    req.fields = []
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert any(fact.fieldKey == "symptom" and fact.status == "CONFIRMED" for fact in result.facts)


@pytest.mark.parametrize("previous", STORED_QUESTIONS)
@pytest.mark.parametrize("text", ["똥", "엥", "비용 얼마들어요?", "사진이 없는데 괜찮을까요?"])
def test_redirect_and_side_questions_preserve_whole_heating_question(previous, text):
    req = chat(("AI", previous), ("CUSTOMER", text), ask_counts={"symptom": 0})
    req.fields = []
    provider = (
        OffTopicProvider(evidence_for(req), work_category=None)
        if text == "똥"
        else FakeProvider(work_category=None)
    )
    result = run(req, provider)
    assert result.nextAction.targetFieldKeys == []
    assert result.nextAction.action in {"ASK_MORE_INFO", "ANSWER_SIDE_QUESTION"}
    assert result.reply.content.endswith(EXPECTED_QUESTION)
    assert result.reply.content.count(PHOTO_REQUEST) == 1
    if text == "똥":
        assert result.reply.content == f"{OFF_TOPIC_REPLY}\n\n{EXPECTED_QUESTION}"
    elif text == "엥":
        assert result.reply.content == f"{UNCLEAR_REPLY_PREFIX} {EXPECTED_QUESTION}"
    elif text == "비용 얼마들어요?":
        assert result.reply.content == f"{COST_REPLY}\n\n{EXPECTED_QUESTION}"
    else:
        assert "글로만 접수" in result.reply.content
