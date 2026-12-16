"""상담 흐름 보완: 알아듣지 못한 답 다시 묻기, 작업 유형 '몰라요'에 점검 제안, 상황별 넘김 문구."""

import pytest

from app.intake.contracts import Photo
from app.intake.cost_rules import COST_REPLY
from app.intake.graph import (
    AUTO_BOOKING_OFF_REPLY,
    HEATING_QUESTION,
    OWNER_INTAKE_GUIDANCE,
    SCHEDULE_READY_REPLY,
    SCHEDULE_REPEAT_REPLY,
    WORK_ESCALATION_REPLY,
)
from app.intake.unclear_rules import (
    GENERAL_REASK,
    UNCLEAR_ESCALATION_REPLY,
    UNCLEAR_REPLY_PREFIX,
    is_unclear_reply,
)
from app.intake.work_category_rules import (
    INSPECTION_SUGGESTION,
    INSPECTION_SUGGESTION_REASK,
    REPAIR_QUESTION,
    REPAIR_SUGGESTION,
    WORK_CATEGORY_QUESTION,
    WORK_CATEGORY_REASK,
    WORK_CATEGORY_RETRY_QUESTIONS,
)
from tests.test_intake_graph import FakeProvider, payload, run

GREETING = (
    "안녕하세요! 보일러 접수를 도와드리는 덕구예요.\n"
    "접수에 필요한 내용을 차례로 여쭤볼게요.\n"
    "현재 어떤 불편이 있으신가요?"
)
SYMPTOM_FIELD = {
    "fieldKey": "symptom",
    "value": "난방이 안 돼요",
    "source": "CUSTOMER",
    "status": "CONFIRMED",
}


def chat(*turns, ask_counts=None, automatic=True, categories=("REPAIR", "INSPECTION"), photos=None):
    """turns: (보낸 사람, 내용) 차례. 증상은 이미 확인된 상태로 둔다."""
    messages = [
        {
            "messageId": 100 + i,
            "sender": sender,
            "content": content,
            "createdAt": "2026-12-14T10:00:00+09:00",
        }
        for i, (sender, content) in enumerate(turns)
    ]
    return payload(
        fields=[SYMPTOM_FIELD],
        messages=messages,
        photos=photos or [],
        ask_counts=ask_counts,
        business={"activeWorkCategories": list(categories), "autoBookingEnabled": automatic},
    )


@pytest.mark.parametrize(
    "text", ["엥", "뭐요", "뭐라고요?", "네?", "ㅋㅋㅋ", "?", "...", "무슨 말이에요?", "음"]
)
def test_meaningless_short_replies_are_unclear(text):
    assert is_unclear_reply(text)


@pytest.mark.parametrize(
    "text",
    ["네", "아니요", "몰라요", "잘 모르겠는데요", "수리요", "난방이 안 돼요", "어제부터요", ""],
)
def test_answers_with_meaning_are_not_unclear(text):
    assert not is_unclear_reply(text)


def test_screenshot_flow_unknown_work_type_gets_inspection_suggestion_not_same_question():
    req = chat(
        ("AI", WORK_CATEGORY_QUESTION),
        ("CUSTOMER", "잘 모르겠는데요"),
        ask_counts={"work_category": 0},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.reply.content == INSPECTION_SUGGESTION


@pytest.mark.parametrize("answer", ["몰라요", "모르겠어요", "잘 몰라요"])
def test_plain_unknown_after_retry_question_also_gets_suggestion(answer):
    req = chat(
        ("AI", WORK_CATEGORY_RETRY_QUESTIONS[0]),
        ("CUSTOMER", answer),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.reply.content == INSPECTION_SUGGESTION


def test_unknown_model_name_is_not_unknown_work_type():
    req = chat(
        ("AI", WORK_CATEGORY_QUESTION),
        ("CUSTOMER", "모델명은 몰라요"),
        ask_counts={"work_category": 0},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.reply.content != INSPECTION_SUGGESTION


def test_suggestion_is_tried_once_even_at_question_limit():
    req = chat(
        ("AI", WORK_CATEGORY_RETRY_QUESTIONS[1]),
        ("CUSTOMER", "몰라요"),
        ask_counts={"work_category": 2},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.reply.content == INSPECTION_SUGGESTION


@pytest.mark.parametrize("answer", ["네", "좋아요", "네, 그렇게 해주세요"])
def test_accepting_suggestion_confirms_inspection(answer):
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", answer),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.workCategory.value == "INSPECTION"
    assert result.workCategory.status == "CONFIRMED"
    assert result.nextAction.action == "CHECK_SCHEDULE"


def test_accepted_inspection_with_auto_booking_off_explains_schedule_handoff():
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", "네"),
        ask_counts={"work_category": 1},
        automatic=False,
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.reply.content == f"{AUTO_BOOKING_OFF_REPLY}\n\n{OWNER_INTAKE_GUIDANCE}"


def test_accepted_inspection_stays_on_later_turns():
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", "네"),
        ("AI", "접수된 정보를 바탕으로 방문 가능한 시간을 확인해 주세요."),
        ("CUSTOMER", "내일 오후가 좋아요"),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.workCategory.value == "INSPECTION"
    assert result.workCategory.status == "CONFIRMED"


def test_naming_other_work_after_accepting_uses_new_answer():
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", "네"),
        ("AI", "접수된 정보를 바탕으로 방문 가능한 시간을 확인해 주세요."),
        ("CUSTOMER", "아 그냥 수리로 해주세요"),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.workCategory.value == "REPAIR"


@pytest.mark.parametrize("answer", ["몰라요", "잘 모르겠어요", "아니요", "싫어요"])
def test_unknown_or_refusal_after_suggestion_goes_to_owner(answer):
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", answer),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.reply.content == WORK_ESCALATION_REPLY


def test_choosing_repair_after_suggestion_uses_repair():
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", "수리요"),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "CHECK_SCHEDULE"


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (None, WORK_CATEGORY_QUESTION),
        (0, WORK_CATEGORY_RETRY_QUESTIONS[0]),
        (1, WORK_CATEGORY_RETRY_QUESTIONS[1]),
    ],
)
def test_work_type_question_changes_wording_each_time(count, expected):
    req = chat(
        ("CUSTOMER", "보일러가 이상해요"),
        ask_counts={} if count is None else {"work_category": count},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.reply.content == expected


@pytest.mark.parametrize(
    ("previous", "reask"),
    [
        (WORK_CATEGORY_QUESTION, WORK_CATEGORY_REASK),
        (INSPECTION_SUGGESTION, INSPECTION_SUGGESTION_REASK),
        (GREETING, GENERAL_REASK),
    ],
)
def test_unclear_reply_reasks_without_using_question_count(previous, reask):
    req = chat(("AI", previous), ("CUSTOMER", "엥"), ask_counts={"work_category": 1})
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == []
    assert result.reply.content == f"{UNCLEAR_REPLY_PREFIX} {reask}"


def test_unclear_reply_to_suggestion_reask_then_yes_confirms_inspection():
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", "네?"),
        ("AI", f"{UNCLEAR_REPLY_PREFIX} {INSPECTION_SUGGESTION_REASK}"),
        ("CUSTOMER", "네"),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.workCategory.value == "INSPECTION"


def test_second_unclear_reply_in_a_row_goes_to_owner():
    req = chat(
        ("AI", WORK_CATEGORY_QUESTION),
        ("CUSTOMER", "엥"),
        ("AI", f"{UNCLEAR_REPLY_PREFIX} {WORK_CATEGORY_REASK}"),
        ("CUSTOMER", "뭐요"),
        ask_counts={"work_category": 0},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.nextAction.ruleReason == "LOW_CONFIDENCE"
    assert result.reply.content == UNCLEAR_ESCALATION_REPLY


def test_unclear_text_with_photo_is_left_to_photo_analysis():
    req = chat(("AI", GREETING), ("CUSTOMER", "?"))
    req = req.model_copy(
        update={
            "photos": [
                Photo(photoId=56, messageId=101, imageUrl="https://example.org/temporary.png")
            ]
        }
    )
    result = run(req, FakeProvider(work_category=None))
    assert not result.reply.content.startswith(UNCLEAR_REPLY_PREFIX)


@pytest.mark.parametrize("text", ["ㅇㅇ", "ㅇㅋ", "ㄴㄴ", "ㅇㅇㅇ", "ㅇㅋ!"])
def test_chat_shorthand_yes_no_is_not_unclear(text):
    assert not is_unclear_reply(text)


@pytest.mark.parametrize("answer", ["ㅇㅇ", "ㅇㅋ"])
def test_chat_shorthand_yes_accepts_suggestion(answer):
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", answer),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.workCategory.value == "INSPECTION"
    assert result.nextAction.action == "CHECK_SCHEDULE"


def test_chat_shorthand_no_refuses_suggestion():
    req = chat(
        ("AI", INSPECTION_SUGGESTION),
        ("CUSTOMER", "ㄴㄴ"),
        ask_counts={"work_category": 1},
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.reply.content == WORK_ESCALATION_REPLY


@pytest.mark.parametrize("previous", [WORK_CATEGORY_QUESTION, WORK_CATEGORY_RETRY_QUESTIONS[0]])
def test_no_automatic_booking_without_inspection_gets_owner_check(previous):
    req = chat(
        ("AI", previous),
        ("CUSTOMER", "몰라요"),
        ask_counts={"work_category": 0},
        categories=("REPAIR",),
        automatic=False,
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "COMPLETE"
    assert result.reply.content == f"{WORK_ESCALATION_REPLY}\n\n{OWNER_INTAKE_GUIDANCE}"
    assert result.reply.content != INSPECTION_SUGGESTION


@pytest.mark.parametrize("answer", ["난방만요", "온수는 잘 나와요. 난방만 안 돼요", "둘 다요"])
def test_greeting_does_not_spend_symptom_question_or_skip_heating(answer):
    turns = [("AI", GREETING)]
    results = []
    for text in ("안녕하세요!", "방이 너무 추워요", answer):
        turns.append(("CUSTOMER", text))
        req = chat(*turns, categories=("REPAIR",), ask_counts=_spring_ask_counts(results))
        req.fields = []
        result = run(req, FakeProvider(work_category=None))
        results.append(result)
        turns.append(("AI", result.reply.content))
    assert results[0].reply.content.startswith("안녕하세요")
    assert results[0].nextAction.targetFieldKeys == []
    assert results[1].reply.content == HEATING_QUESTION
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert (result.facts[0].value == "난방 및 온수 안 됨") == (answer == "둘 다요")


@pytest.mark.parametrize("answer", ["네 부탁드려요", "네, 방문해 주세요", "예 부탁드립니다"])
def test_polite_visit_acceptance_requires_proposal(answer):
    req = chat(("AI", REPAIR_SUGGESTION), ("CUSTOMER", answer), categories=("REPAIR",))
    model = FakeProvider(work_category=None)
    assert run(req, model).nextAction.action == "CHECK_SCHEDULE"
    req.messages[0].content = WORK_CATEGORY_QUESTION
    assert run(req, model).nextAction.action != "CHECK_SCHEDULE"


@pytest.mark.parametrize("inferred", [None, "INSPECTION", "REPAIR", "LEAK", "REPLACEMENT"])
@pytest.mark.parametrize("with_photo", [False, True])
def test_heating_intake_waits_for_work_answer(inferred, with_photo):
    turns = [("AI", GREETING), ("CUSTOMER", "방이 안따뜻해요")]
    req = chat(*turns, categories=("REPAIR",))
    req.fields = []
    model = FakeProvider(work_category=inferred)
    first = run(req, model)
    assert first.nextAction.action == "ASK_MORE_INFO"
    assert first.nextAction.targetFieldKeys == ["symptom"]
    assert "온수" in first.reply.content

    turns.extend([("AI", first.reply.content), ("CUSTOMER", "난방이 안되는거 같아요")])
    req = chat(*turns, categories=("REPAIR",), ask_counts={"symptom": 0})
    req.fields[0].value = first.facts[0].value
    req.fields[0].messageId = 101
    if with_photo:
        req.photos = [Photo(photoId=56, messageId=103, imageUrl="https://example.org/photo")]
        model.image_facts = [
            {
                "fieldKey": "manufacturer",
                "value": "경동나비엔",
                "source": "PHOTO",
                "evidence": {"photoId": 56},
                "observedText": "경동나비엔",
            }
        ]
    second = run(req, model)
    assert ("보일러 제조사: 경동나비엔" in second.reply.content) == with_photo
    if with_photo:
        assert "확인해 주세요" not in second.reply.content
        assert second.reply.content.count("?") == 1
    assert "증상:" not in second.reply.content
    assert model.image_calls == int(with_photo)
    assert not second.conflicts
    assert second.nextAction.action == "ASK_MORE_INFO"
    assert second.nextAction.targetFieldKeys == ["work_category"]
    assert "수리" in second.reply.content

    turns.extend([("AI", second.reply.content), ("CUSTOMER", "잘 모르겠어요")])
    req = chat(*turns, categories=("REPAIR",), ask_counts={"symptom": 0, "work_category": 0})
    req.fields[0].value = second.facts[0].value
    req.fields[0].messageId = 103
    result = run(req, model)
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.reply.content == REPAIR_SUGGESTION
    req = chat(
        *turns,
        ("AI", result.reply.content),
        ("CUSTOMER", "네"),
        categories=("REPAIR",),
        ask_counts={"symptom": 0, "work_category": 1},
    )
    accepted = run(req, model)
    assert accepted.workCategory.value == "REPAIR"
    assert accepted.nextAction.action == "CHECK_SCHEDULE"


@pytest.mark.parametrize("text", ["내일 오후도 되나요?", "언제 오실 수 있나요?", "네?", "네？"])
def test_visit_question_waits_for_explicit_acceptance(text):
    turns = [("AI", REPAIR_SUGGESTION), ("CUSTOMER", text)]
    counts = {"work_category": 1}
    model = FakeProvider(work_category=None)
    result = run(chat(*turns, categories=("REPAIR",), ask_counts=counts), model)
    assert not result.nextAction.targetFieldKeys
    assert result.workCategory.status == "UNCONFIRMED"
    assert "수리 방문 시간" in result.reply.content
    if not text.startswith("네"):
        assert "연락처와 주소" in result.reply.content
    for answer, action in [("네 부탁드려요", "CHECK_SCHEDULE"), ("아니요", "ESCALATE_TO_OWNER")]:
        req = chat(
            *turns,
            ("AI", result.reply.content),
            ("CUSTOMER", answer),
            ask_counts=counts,
            categories=("REPAIR",),
        )
        assert run(req, model).nextAction.action == action


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("사진이 없는데 괜찮을까요?", "글로만"),
        ("조절기 사진 보내도 될까요?", "+ 버튼"),
        ("수리 비용은 얼마 정도 나오나요?", COST_REPLY),
        ("모델명은 맞는데 오류코드는 달라요", "정확한 오류코드"),
        ("네, 맞아요", "사진 내용을 확인"),
    ],
)
def test_side_question_preserves_work_prompt_and_does_not_book(text, answer):
    prompt = "사진에서 이렇게 읽었어요.\n오류코드: E003\n\n" + REPAIR_QUESTION
    turns = [("AI", prompt), ("CUSTOMER", text)]
    counts = {"work_category": 0}
    model = FakeProvider()
    result = run(chat(*turns, categories=("REPAIR",), ask_counts=counts), model)
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert not result.nextAction.targetFieldKeys and not result.facts
    assert result.workCategory.status == "UNCONFIRMED"
    assert answer in result.reply.content and "E003" not in result.reply.content
    assert result.reply.content.endswith(REPAIR_QUESTION)
    req = chat(
        *turns,
        ("AI", result.reply.content),
        ("CUSTOMER", "잘 모르겠어요"),
        categories=("REPAIR",),
        ask_counts=counts,
    )
    assert run(req, model).reply.content == REPAIR_SUGGESTION


def test_help_preserves_safety_and_scheduling_limits():
    req = chat(("AI", GREETING), ("CUSTOMER", "내일 오후도 되나요?"), automatic=False)
    model = FakeProvider(work_category=None)
    assert "사장님이 일정을 확인" in run(req, model).reply.content
    req.messages[-1].content = "좀 추운거 같아요. 조절기 사진 보여 드리면 되나요?"
    req.fields = []
    assert "+ 버튼" in run(req, model).reply.content
    req.messages[-1].content = "가스 냄새가 나요. 사진 보내도 될까요?"
    result = run(req, model)
    assert result.nextAction.ruleReason == "SAFETY" and "+ 버튼" not in result.reply.content


@pytest.mark.parametrize("answer", ["아니요", "잘 모르겠어요", "사장님 확인"])
def test_declining_repair_does_not_offer_slots(answer):
    req = chat(("AI", REPAIR_SUGGESTION), ("CUSTOMER", answer), categories=("REPAIR",))
    assert run(req, FakeProvider()).nextAction.action == "ESCALATE_TO_OWNER"


def test_later_photo_keeps_accepted_repair_without_repeating_old_readings():
    req = chat(
        ("AI", REPAIR_SUGGESTION),
        ("CUSTOMER", "네"),
        ("AI", SCHEDULE_READY_REPLY),
        ("CUSTOMER", "조절기 사진이에요"),
        categories=("REPAIR",),
    )
    req.photos = [Photo(photoId=57, messageId=103, imageUrl="https://example.org/photo")]
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert "사진에서 읽은 정보가 없어요" in result.reply.content
    assert result.reply.content.endswith(SCHEDULE_REPEAT_REPLY)


@pytest.mark.parametrize(
    "text", ["집이 좀 추워요", "방이 너무 추운데요?", "실내가 추워요", "안녕하세요, 방이 추워요"]
)
def test_cold_room_is_not_a_confirmed_heating_failure(text):
    req = chat(("AI", GREETING), ("CUSTOMER", text), categories=("REPAIR",))
    req.fields = []
    model = FakeProvider(
        work_category="REPAIR",
        text_facts=[
            dict(
                fieldKey="symptom",
                value="난방이 안 돼요",
                observedText=text,
                source="CUSTOMER",
                evidence={"messageId": 101},
            )
        ],
    )
    first = run(req, model)
    assert first.nextAction.targetFieldKeys == ["symptom"]
    assert first.facts[0].status == "UNCONFIRMED"
    assert "난방만" in first.reply.content and "온수" in first.reply.content
    req = chat(
        ("AI", GREETING),
        ("CUSTOMER", text),
        ("AI", first.reply.content),
        ("CUSTOMER", "난방이 잘 안되는거 같은데요?"),
        categories=("REPAIR",),
        ask_counts={"symptom": 0},
    )
    req.fields = []
    req.photos = [Photo(photoId=56, messageId=103, imageUrl="https://example.org/photo")]
    second = run(req, model)
    assert second.nextAction.targetFieldKeys == ["work_category"]
    assert not second.conflicts
    assert "글로 계속 상담" in second.reply.content


def test_photo_alone_preserves_question_even_at_work_limit():
    req = chat(
        ("AI", "이전 사진의 정보\n\n" + REPAIR_SUGGESTION),
        ("CUSTOMER", ""),
        categories=("REPAIR",),
        ask_counts={"work_category": 2},
        photos=[Photo(photoId=56, messageId=101, imageUrl="https://example.org/photo")],
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == []
    assert result.reply.content.endswith(REPAIR_SUGGESTION)
    assert "이전 사진" not in result.reply.content


def test_unknown_work_does_not_finish_without_a_symptom():
    req = chat(
        ("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "잘 모르겠어요"), categories=("REPAIR",)
    )
    req.fields = []
    result = run(req, FakeProvider(work_category="INSPECTION"))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["symptom"]


def test_heating_only_answer_refines_room_temperature():
    req = chat(("CUSTOMER", "난방만 안 돼요"), ask_counts={"symptom": 0})
    req.fields[0].value = "방이 안 따뜻해요"
    result = run(req, FakeProvider())
    assert not result.conflicts
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.facts[0].value == "난방만 안 돼요"


def test_leak_symptom_is_not_a_request_for_leak_work():
    req = chat(("CUSTOMER", "물이 새요"), categories=("LEAK",))
    req.fields[0].value = "물이 새요"
    result = run(req, FakeProvider(work_category="LEAK"))
    assert result.nextAction.targetFieldKeys == ["work_category"]


def test_newline_separates_refused_inspection_from_requested_repair():
    req = chat(("CUSTOMER", "점검은 필요없어요\n수리해주세요"))
    assert run(req, FakeProvider()).nextAction.action == "CHECK_SCHEDULE"
    assert run(req, FakeProvider(work_category="INSPECTION")).workCategory.status == "UNCONFIRMED"


def test_requested_part_replacement_is_still_repair():
    req = chat(("CUSTOMER", "조절기를 교체하고 싶어요."))
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "CHECK_SCHEDULE"


def test_schedule_ready_points_to_visit_screen():
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "수리요"))
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content == SCHEDULE_READY_REPLY


@pytest.mark.parametrize(
    "previous",
    [
        SCHEDULE_READY_REPLY,
        SCHEDULE_REPEAT_REPLY,
        "접수된 정보를 바탕으로 방문 가능한 시간을 확인해 주세요.",
    ],
)
@pytest.mark.parametrize("answer", ["오늘 4시쯤 가능한가요", "?", "뭐소리야"])
def test_schedule_reply_is_not_repeated_word_for_word(previous, answer):
    req = chat(
        ("AI", WORK_CATEGORY_QUESTION),
        ("CUSTOMER", "수리요"),
        ("AI", previous),
        ("CUSTOMER", answer),
        ask_counts={"work_category": 0},
    )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content == SCHEDULE_REPEAT_REPLY


def _spring_ask_counts(results):
    """Spring처럼 적용된 질문 판단의 대상 항목을 세고 최초 질문 하나를 뺀다."""
    counts = {}
    for result in results:
        if result.nextAction.action in {"ASK_MORE_INFO", "REQUEST_IMAGE"}:
            for key in result.nextAction.targetFieldKeys:
                counts[key] = counts.get(key, 0) + 1
    return {key: sent - 1 for key, sent in counts.items()}


def test_same_photo_alone_again_and_again_reaches_the_question_limit():
    """QA: 같은 보일러 사진만 계속 보내면 같은 질문을 끝없이 되풀이했다."""
    turns = [("AI", GREETING)]
    results = []
    for photo_id in range(1, 7):
        turns.append(("CUSTOMER", ""))
        message_id = 100 + len(turns) - 1
        photos = [
            Photo(photoId=n, messageId=100 + 2 * n - 1, imageUrl="https://example.org/photo")
            for n in range(1, photo_id + 1)
        ]
        req = chat(
            *turns,
            ask_counts=_spring_ask_counts(results),
            categories=("REPAIR",),
            photos=photos,
        )
        req.fields = []
        req.processedPhotoIds = list(range(1, photo_id))
        assert req.photos[-1].messageId == message_id
        result = run(req, FakeProvider(work_category=None))
        results.append(result)
        if result.nextAction.action != "ASK_MORE_INFO":
            break
        turns.append(("AI", result.reply.content))
    questions = [r.reply.content.rsplit("\n\n", 1)[-1] for r in results]
    assert results[-1].nextAction.action == "ESCALATE_TO_OWNER"
    assert len(results) <= 5
    # 같은 질문을 그대로 되풀이하는 것은 한 번까지만이다.
    assert all(a != b for a, b in zip(questions, questions[2:], strict=False))


@pytest.mark.parametrize(
    "question",
    [
        "난방·온수·전원 중 어떤 부분이 작동하지 않는지 알려주실 수 있을까요?",
        "난방, 온수, 전원 중 어떤 부분이 작동하지 않는지 알려주실 수 있을까요?\n"
        "가능하시다면 보일러 본체(모델명 스티커)와 조절기 사진도 함께 보내주세요.",
    ],
)
def test_photo_alone_after_a_question_still_repeats_it_once(question):
    req = chat(
        ("AI", GREETING),
        ("CUSTOMER", "보일러가 이상해요"),
        ("AI", question),
        ("CUSTOMER", ""),
        categories=("REPAIR",),
        ask_counts={"symptom": 0},
        photos=[Photo(photoId=56, messageId=103, imageUrl="https://example.org/photo")],
    )
    req.fields = []
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.targetFieldKeys == []
    assert result.reply.content.endswith("어떤 부분이 작동하지 않는지 알려주실 수 있을까요?")
