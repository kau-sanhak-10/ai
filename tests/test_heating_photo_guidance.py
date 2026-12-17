"""C-05·C-07: 고객 메시지 수에 따라 프론트 사진 안내의 중복과 누락을 막는다."""

import pytest

from app.intake.cost_rules import COST_REPLY
from app.intake.off_topic_rules import OFF_TOPIC_REPLY
from app.intake.symptom_rules import heating_complaint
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
    f"{COST_REPLY}\n\n{OFF_TOPIC_REPLY}\n\n{LEGACY_QUESTION}",
]


@pytest.mark.parametrize(
    ("history", "photo_count"),
    [
        ([("AI", GREETING)], 0),
        (
            [
                ("AI", GREETING),
                ("CUSTOMER", "안녕하세요"),
                ("AI", "안녕하세요! 보일러를 쓰시면서 어떤 점이 불편하셨어요?"),
            ],
            1,
        ),
        ([("CUSTOMER", OFF_TOPIC_REPLY), ("AI", GREETING)], 1),
    ],
)
@pytest.mark.parametrize("text", ["방이 좀 추워요", "너무 집이 추워요", "집이 너무 추워요"])
def test_heating_question_complements_frontend_photo_notice(history, photo_count, text):
    req = chat(*history, ("CUSTOMER", text))
    req.fields = []
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["symptom"]
    assert result.reply.content == (EXPECTED_QUESTION if photo_count else LEGACY_QUESTION)
    assert result.reply.content.count(PHOTO_REQUEST) == photo_count


@pytest.mark.parametrize("text", ["방이 좀 추워요", "너무 집이 추워요", "집이 너무 추워요"])
def test_cold_room_after_off_topic_reply_includes_optional_photo_request(text):
    req = chat(("AI", GREETING), ("CUSTOMER", "똥"))
    req.fields = []
    redirected = run(req, OffTopicProvider(evidence_for(req), work_category=None))

    turns = [
        ("AI", GREETING),
        ("CUSTOMER", "똥"),
        ("AI", redirected.reply.content),
        ("CUSTOMER", text),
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

    turns.extend([("AI", result.reply.content), ("CUSTOMER", "난방만요")])
    req = chat(*turns, ask_counts={"symptom": 0})
    req.fields = []
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert PHOTO_REQUEST not in result.reply.content


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("너무 집이 추워요", True),
        ("너무집이추워요", True),
        ("너무 방이 추워요", True),
        ("너무 집안이 추워요", True),
        ("너무 집이 춥습니다", True),
        ("안녕하세요 너무 집이 추워요.", True),
        ("집이 너무 추워요", True),
        ("밖이 너무 추워요", False),
        ("너무 날씨가 추워요", False),
        ("너무 집이 좋아요", False),
        ("너무 집이 춥지 않아요", False),
        ("너무 집이 추우면 수리할게요", False),
        ("너무 집이 추운지는 모르겠어요", False),
        ("'너무 집이 추워요'라고 말했어요", False),
    ],
)
def test_cold_word_order_still_requires_a_current_indoor_complaint(text, expected):
    assert heating_complaint(text) is expected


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
@pytest.mark.parametrize("history", [[], [("CUSTOMER", "방이 좀 추워요")]])
def test_heating_followup_photo_notice_depends_on_customer_message_count(previous, text, history):
    req = chat(*history, ("AI", previous), ("CUSTOMER", text), ask_counts={"symptom": 0})
    req.fields = []
    provider = (
        OffTopicProvider(evidence_for(req), work_category=None)
        if text == "똥"
        else FakeProvider(work_category=None)
    )
    result = run(req, provider)
    assert result.nextAction.targetFieldKeys == []
    assert result.nextAction.action in {"ASK_MORE_INFO", "ANSWER_SIDE_QUESTION"}
    photo_count = int(bool(history))
    question = EXPECTED_QUESTION if photo_count else LEGACY_QUESTION
    assert result.reply.content.endswith(question)
    assert result.reply.content.count(PHOTO_REQUEST) == photo_count
    if text == "똥":
        assert result.reply.content == f"{OFF_TOPIC_REPLY}\n\n{question}"
    elif text == "엥":
        assert result.reply.content == f"{UNCLEAR_REPLY_PREFIX} {question}"
    elif text == "비용 얼마들어요?":
        assert result.reply.content == f"{COST_REPLY}\n\n{question}"
    else:
        assert "글로만 접수" in result.reply.content
