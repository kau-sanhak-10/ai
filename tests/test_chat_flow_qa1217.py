"""12/17 dev QA: 접수가 끝난 뒤 대화, 고장이 아닌 작업 요청, 사람 연결, 접수 그만두기."""

import pytest

from app.intake.graph import (
    NON_REPAIR_WORK_REASON,
    NON_REPAIR_WORK_REPLY,
    SCHEDULE_PROCEED_REPLY,
    SCHEDULE_READY_REPLY,
    SCHEDULE_REPEAT_REPLY,
    SCHEDULE_UPDATED_REPLY,
)
from app.intake.intent_rules import normalize_customer_intent
from app.intake.unclear_rules import CONTACT_IN_CHAT_REPLY, QUIT_REPLY, THANKS_REPLY
from app.intake.work_category_rules import (
    REPAIR_QUESTION,
    REPAIR_SUGGESTION,
    requests_non_repair_work,
)
from tests.test_chat_flow_unclear_and_suggestion import GREETING, chat
from tests.test_intake_graph import FakeProvider, run

SYMPTOM_QUESTION = (
    "난방, 온수, 전원 중 어떤 부분이 작동하지 않는지 알려주실 수 있을까요?\n"
    "가능하시다면 보일러 본체(모델명 스티커)와 조절기 사진도 함께 보내주세요."
)


def scheduled(text, previous=SCHEDULE_READY_REPLY):
    return chat(
        ("AI", GREETING),
        ("CUSTOMER", "난방이 안 돼요"),
        ("AI", REPAIR_QUESTION),
        ("CUSTOMER", "수리"),
        ("AI", previous),
        ("CUSTOMER", text),
        ask_counts={"work_category": 0},
        categories=("REPAIR",),
    )


@pytest.mark.parametrize("text", ["감사합니다~", "네 감사해요", "고마워요!", "수고하세요"])
def test_thanks_after_schedule_guide_gets_thanks_not_schedule_notice(text):
    result = run(scheduled(text), FakeProvider())
    # 일정 안내로 보내야 고객 화면에 접수 이동 창이 다시 뜬다.
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content == f"{THANKS_REPLY}\n\n{SCHEDULE_PROCEED_REPLY}"


@pytest.mark.parametrize(
    "text",
    [
        "서울시 마포구 망원동 123-4 이고 010-1234-5678 이에요",
        "01012345678",
        "서울시 마포구 망원로 12",
    ],
)
def test_contact_typed_in_chat_points_to_intake_form(text):
    result = run(scheduled(text), FakeProvider())
    # 일정 안내로 보내야 고객 화면에 접수 이동 창이 다시 뜬다.
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content == f"{CONTACT_IN_CHAT_REPLY}\n\n{SCHEDULE_PROCEED_REPLY}"


def test_time_request_in_chat_still_gets_schedule_notice():
    result = run(scheduled("내일 오후 2시에 와주세요"), FakeProvider())
    assert result.reply.content == SCHEDULE_REPEAT_REPLY


def test_schedule_stage_continues_after_proceed_reply():
    result = run(scheduled("언제 와요?", previous=SCHEDULE_PROCEED_REPLY), FakeProvider())
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content == SCHEDULE_REPEAT_REPLY


def test_new_error_code_after_schedule_guide_is_acknowledged():
    req = scheduled("아 그리고 에러코드 95번도 떠요")
    latest = req.messages[-1].messageId
    provider = FakeProvider(
        text_facts=[
            {
                "fieldKey": "error_code",
                "value": "95",
                "source": "CUSTOMER",
                "evidence": {"messageId": latest},
                "observedText": "에러코드 95번",
            }
        ]
    )
    result = run(req, provider)
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content == SCHEDULE_UPDATED_REPLY


def test_same_value_again_is_not_reported_as_update():
    req = scheduled("난방이 안 돼요")
    latest = req.messages[-1].messageId
    provider = FakeProvider(
        text_facts=[
            {
                "fieldKey": "symptom",
                "value": "난방이 안 돼요",
                "source": "CUSTOMER",
                "evidence": {"messageId": latest},
                "observedText": "난방이 안 돼요",
            }
        ]
    )
    result = run(req, provider)
    assert result.reply.content == SCHEDULE_REPEAT_REPLY


@pytest.mark.parametrize(
    "text", ["아 그냥 취소할게요", "아 그냥 됐어요 안 할래요", "접수 그만할게요", "접수는 됐어요"]
)
def test_quit_gets_stop_notice_without_another_question(text):
    collecting = chat(
        ("AI", GREETING),
        ("CUSTOMER", "보일러가 고장났는데"),
        ("AI", SYMPTOM_QUESTION),
        ("CUSTOMER", text),
        ask_counts={"symptom": 0},
    )
    collecting.fields = []
    for req in (collecting, scheduled(text)):
        result = run(req, FakeProvider(work_category=None))
        assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
        assert result.reply.content == QUIT_REPLY


def test_no_after_repair_suggestion_is_not_quit():
    req = chat(
        ("AI", REPAIR_SUGGESTION), ("CUSTOMER", "안 할래요"), ask_counts={"work_category": 0}
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.reply.content != QUIT_REPLY


@pytest.mark.parametrize(
    "text",
    [
        "보일러가 15년 넘어서 교체하고 싶어요",
        "새로 이사 와서 보일러 설치하려고요",
        "이사 가는데 보일러 떼서 옮겨 달 수 있어요?",
        "난방 배관 청소하고 싶어요",
        "보일러 바꾸고 싶어요",
        "교체 가능한가요?",
    ],
)
def test_non_repair_request_goes_to_owner_without_symptom_question(text):
    assert requests_non_repair_work(text)
    req = chat(("AI", GREETING), ("CUSTOMER", text), categories=("REPAIR",))
    req.fields = []
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "COMPLETE"
    assert result.nextAction.reason == NON_REPAIR_WORK_REASON
    assert result.reply.content == NON_REPAIR_WORK_REPLY


@pytest.mark.parametrize(
    "text",
    [
        "교체는 하고 싶지 않아요",
        "밸브 교체해 주세요",
        "설치한 지 3년 됐어요",
        "교체 비용 얼마예요",
        "온수가 안 나와요",
    ],
)
def test_other_mentions_are_not_non_repair_requests(text):
    assert not requests_non_repair_work(text)


def test_non_repair_request_with_symptom_keeps_normal_flow():
    req = chat(
        ("AI", GREETING), ("CUSTOMER", "온수가 안 나와서 교체하고 싶어요"), categories=("REPAIR",)
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.reason != NON_REPAIR_WORK_REASON


@pytest.mark.parametrize(
    "text,expected",
    [
        ("사람이랑 얘기할래요", "ASK_OWNER"),
        ("상담사 연결해 주세요", "ASK_OWNER"),
        ("사장님이랑 통화 안 할래요", "OTHER"),
        ("사람이 없어서 와주실 수 있나요", "OTHER"),
    ],
)
def test_person_request_phrases(text, expected):
    assert normalize_customer_intent("OTHER", text, has_observations=False) == expected


def test_thanks_before_schedule_guide_is_not_schedule_note():
    req = chat(("AI", REPAIR_QUESTION), ("CUSTOMER", "감사합니다"), ask_counts={"work_category": 0})
    result = run(req, FakeProvider(work_category=None))
    assert THANKS_REPLY not in result.reply.content


# PR #53 CodeRabbit 지적
@pytest.mark.parametrize(
    "text,expected",
    [
        ("사장님 연결해 주시고 수리는 안 할래요", "ASK_OWNER"),
        ("사람이랑 얘기하고파요", "ASK_OWNER"),
        ("사람이랑 얘기 안 하고파요", "OTHER"),
        ("상담사 근무시간 알려주세요", "OTHER"),
        ("상담원 근무시간 알려주세요", "OTHER"),
        ("사람이랑 얘기 안 할래요", "OTHER"),
    ],
)
def test_person_request_review_cases(text, expected):
    assert normalize_customer_intent("OTHER", text, has_observations=False) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("교체 부탁드려요", True),
        ("교체 요청합니다", True),
        ("보일러 교체해 주실 필요 없어요", False),
        ("보일러 교체하려는 건 아니에요", False),
        ('"교체해 주세요"라는 예문이에요', False),
    ],
)
def test_non_repair_request_review_cases(text, expected):
    assert requests_non_repair_work(text) is expected


def test_explicit_cancel_after_repair_suggestion_is_quit():
    req = chat(
        ("AI", REPAIR_SUGGESTION), ("CUSTOMER", "접수 취소할게요"), ask_counts={"work_category": 0}
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.reply.content == QUIT_REPLY


def test_contact_with_new_error_code_keeps_extracted_fact():
    req = scheduled("010-1234-5678이고 에러코드 95도 떠요")
    latest = req.messages[-1].messageId
    provider = FakeProvider(
        text_facts=[
            {
                "fieldKey": "error_code",
                "value": "95",
                "source": "CUSTOMER",
                "evidence": {"messageId": latest},
                "observedText": "에러코드 95",
            }
        ]
    )
    result = run(req, provider)
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert any(f.fieldKey == "error_code" and f.value == "95" for f in result.facts)
    assert result.reply.content == f"{CONTACT_IN_CHAT_REPLY}\n\n{SCHEDULE_UPDATED_REPLY}"


def test_contact_with_safety_report_is_not_sent_to_form():
    result = run(scheduled("010-1234-5678 인데 보일러에서 연기가 나요"), FakeProvider(safety=True))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert CONTACT_IN_CHAT_REPLY not in result.reply.content


@pytest.mark.parametrize("text", ["됐어요", "됐습니다.", "그냥 됐어요", "필요없어요"])
def test_bare_done_is_not_quit(text):
    """사진을 보낸 뒤 '됐어요'(보냈어요)일 수 있어서 상담을 끝내지 않음."""
    for previous in (SYMPTOM_QUESTION, "보일러 조절기 화면이 보이게 사진을 보내 주세요."):
        req = chat(
            ("AI", GREETING),
            ("CUSTOMER", "보일러가 고장났는데"),
            ("AI", previous),
            ("CUSTOMER", text),
            ask_counts={"symptom": 0},
        )
        req.fields = []
        result = run(req, FakeProvider(work_category=None))
        assert result.reply.content != QUIT_REPLY
    result = run(scheduled(text), FakeProvider(work_category=None))
    assert result.reply.content != QUIT_REPLY
