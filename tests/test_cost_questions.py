"""C-07·C-09: 비용 부가질문은 상태·보완 횟수를 유지하고 원래 상담으로 돌아간다."""

import asyncio

import pytest

from app.intake.contracts import IntentEvidence
from app.intake.cost_rules import COST_REPLY, is_cost_question, without_cost_questions
from app.intake.graph import (
    OWNER_CHECK_REPLY,
    SCHEDULE_READY_REPLY,
    SCHEDULE_REPEAT_REPLY,
    WORK_ESCALATION_REPLY,
    build_workflow,
)
from app.intake.rules import load_rules
from app.intake.unclear_rules import UNCLEAR_ESCALATION_REPLY, UNCLEAR_REPLY_PREFIX
from app.intake.work_category_rules import (
    INSPECTION_REPAIR_QUESTION,
    INSPECTION_SUGGESTION,
    REPAIR_QUESTION,
    WORK_CATEGORY_QUESTION,
)
from simulate_ilro_multiturn import SimulatedSpring
from tests.test_chat_flow_unclear_and_suggestion import GREETING, chat
from tests.test_intake_graph import FakeProvider, run


@pytest.mark.parametrize(
    "text",
    [
        "비용은 어느 정도 나와요?",
        "수리비가 얼마예요?",
        "점검비는요?",
        "수리비요?",
        "비용이요?",
        "출장비 있나요?",
        "보일러 교체 가격 알려주세요",
        "견적 궁금해요",
        "요금은 얼마인가요?",
        "금액이 어느 정도 들어요?",
        "얼마예요?",
        "점검은 무료인가요?",
    ],
)
def test_cost_question_phrases(text):
    assert is_cost_question(text)


@pytest.mark.parametrize(
    "text",
    [
        "수리해주세요",
        "비용은 괜찮아요",
        "견적은 이미 받았어요",
        "피자 가격 얼마야?",
        "주식 가격 알려줘",
    ],
)
def test_other_statements_are_not_boiler_cost_questions(text):
    assert not is_cost_question(text)


SYMPTOM_QUESTION = "난방, 온수, 전원 중 어떤 부분이 작동하지 않는지 알려주실 수 있을까요?"


@pytest.mark.parametrize("count", [0, 2])
@pytest.mark.parametrize(
    "previous,continuation",
    [
        (GREETING, "현재 어떤 불편이 있으신가요?"),
        (SYMPTOM_QUESTION, SYMPTOM_QUESTION),
        (WORK_CATEGORY_QUESTION, WORK_CATEGORY_QUESTION),
        (REPAIR_QUESTION, REPAIR_QUESTION),
        (INSPECTION_SUGGESTION, INSPECTION_SUGGESTION),
        (INSPECTION_REPAIR_QUESTION, INSPECTION_REPAIR_QUESTION),
        (SCHEDULE_READY_REPLY, SCHEDULE_REPEAT_REPLY),
        (SCHEDULE_REPEAT_REPLY, SCHEDULE_REPEAT_REPLY),
        (OWNER_CHECK_REPLY, ""),
        (WORK_ESCALATION_REPLY, ""),
    ],
)
def test_cost_answer_respects_stage_without_counting_or_handoff(previous, continuation, count):
    req = chat(
        ("AI", previous),
        ("CUSTOMER", "수리비가 얼마예요?"),
        ask_counts={"symptom": count, "work_category": count},
    )
    if previous in {GREETING, SYMPTOM_QUESTION}:
        req.fields = []
    result = run(req, FakeProvider())
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert result.nextAction.targetFieldKeys == []
    assert result.reply.content == (
        f"{COST_REPLY}\n\n{continuation}" if continuation else COST_REPLY
    )
    assert result.workCategory.status == "UNCONFIRMED"
    assert req.askCounts == {"symptom": count, "work_category": count}


def append_turn(req, result, text):
    latest = req.messages[-1]
    req.messages.extend(
        [
            latest.model_copy(
                update={
                    "messageId": latest.messageId + 1,
                    "sender": "AI",
                    "content": result.reply.content,
                }
            ),
            latest.model_copy(update={"messageId": latest.messageId + 2, "content": text}),
        ]
    )


@pytest.mark.parametrize(
    "previous,answer,category,expected",
    [
        (WORK_CATEGORY_QUESTION, "몰라요", None, "ASK_MORE_INFO"),
        (WORK_CATEGORY_QUESTION, "수리요", "REPAIR", "CHECK_SCHEDULE"),
        (INSPECTION_SUGGESTION, "네", None, "CHECK_SCHEDULE"),
        (INSPECTION_REPAIR_QUESTION, "네", None, "ESCALATE_TO_OWNER"),
        (SCHEDULE_READY_REPLY, "엥", "REPAIR", "CHECK_SCHEDULE"),
    ],
)
def test_answer_after_cost_reply_resumes_pending_flow(previous, answer, category, expected):
    req = chat(("AI", previous), ("CUSTOMER", "수리비가 얼마예요?"))
    if previous == SCHEDULE_READY_REPLY:
        req.messages.insert(
            0, req.messages[-1].model_copy(update={"messageId": 99, "content": "수리요"})
        )
    first = run(req, FakeProvider(work_category=category))
    append_turn(req, first, answer)
    result = run(req, FakeProvider(work_category=category))
    assert result.nextAction.action == expected
    if answer == "몰라요":
        assert result.reply.content == INSPECTION_SUGGESTION
    if previous == INSPECTION_SUGGESTION:
        assert result.workCategory.value == "INSPECTION"


def test_repeated_cost_questions_do_not_accumulate_prefixes_or_followup_counts():
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "비용은 어느 정도 나와요?"))
    db = SimulatedSpring(ask_counts={"work_category": 2})
    db.messages = req.messages[:-1]
    db.next_message_id = db.messages[-1].messageId
    db.fields = {field.fieldKey: field for field in req.fields}
    for text in ["비용은 어느 정도 나와요?", "수리비가 얼마예요?", "얼마예요?"]:
        db.add_customer_message(text)
        result = run(db.make_request(), FakeProvider(work_category=None))
        assert result.reply.content == f"{COST_REPLY}\n\n{WORK_CATEGORY_QUESTION}"
        assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
        assert db.apply_result(result) == "APPLIED"
        assert db.ask_counts == {"work_category": 2}


def test_cost_does_not_hide_new_work_selection():
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "수리해주세요. 비용은 얼마예요?"))
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.workCategory.value == "REPAIR"
    assert result.reply.content.startswith(COST_REPLY)


def test_cost_does_not_hide_new_symptom():
    req = chat(("AI", SYMPTOM_QUESTION), ("CUSTOMER", "온수가 안 나와요. 비용은 얼마예요?"))
    req.fields = []
    result = run(
        req,
        FakeProvider(
            work_category=None,
            text_facts=[
                dict(
                    fieldKey="symptom",
                    value="온수가 안 나와요",
                    source="CUSTOMER",
                    evidence={"messageId": 101},
                )
            ],
        ),
    )
    assert result.facts[0].value == "온수가 안 나와요"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.reply.content.startswith(COST_REPLY)


def test_pure_cost_bypasses_wrong_off_topic_prediction_and_manual_search():
    class Provider(FakeProvider):
        def extract_message(self, messages):
            raw = super().extract_message(messages)
            raw.offTopicEvidence = IntentEvidence(
                messageId=messages[-1].messageId, observedText=messages[-1].content
            )
            return raw

    def no_search(*args):
        raise AssertionError("비용 문의로 매뉴얼을 검색하지 않아야 합니다")

    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "출장비는요?"))
    req.fields.extend(
        req.fields[0].model_copy(update={"fieldKey": key, "value": value})
        for key, value in [("manufacturer", "경동나비엔"), ("model", "NCB")]
    )
    graph = build_workflow(Provider(), load_rules(), manual_search=no_search)
    result = graph.invoke({"request": req, "observations": []})["result"]
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert result.reply.content.startswith(COST_REPLY)


@pytest.mark.parametrize(
    "text,safety", [("비용이 얼마예요?", True), ("비용이 얼마예요? 사장님 연결해주세요", False)]
)
def test_safety_and_explicit_contact_still_take_priority(text, safety):
    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", text))
    result = run(req, FakeProvider(safety=safety))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    if safety:
        assert not result.reply.content.startswith(COST_REPLY)


def test_cost_during_unclear_reask_preserves_following_unclear_limit():
    previous = f"{UNCLEAR_REPLY_PREFIX} {WORK_CATEGORY_QUESTION}"
    req = chat(("AI", previous), ("CUSTOMER", "수리비 얼마예요?"))
    first = run(req, FakeProvider(work_category=None))
    append_turn(req, first, "뭐요")
    result = run(req, FakeProvider(work_category=None))
    assert result.reply.content == UNCLEAR_ESCALATION_REPLY


def test_cost_filter_preserves_question_punctuation():
    req = chat(("AI", INSPECTION_SUGGESTION), ("CUSTOMER", "네? 비용은 얼마예요?"))
    assert without_cost_questions(req.messages)[-1].content == "네?"
    result = run(req, FakeProvider(work_category=None))
    assert result.workCategory.status == "UNCONFIRMED"


def test_async_cost_question_uses_the_same_stage_preserving_response():
    class Provider(FakeProvider):
        async def aextract_message(self, messages):
            return self.extract_message(messages)

    req = chat(("AI", WORK_CATEGORY_QUESTION), ("CUSTOMER", "출장비는요?"))
    graph = build_workflow(Provider(), load_rules(), asynchronous=True)
    result = asyncio.run(graph.ainvoke({"request": req, "observations": []}))["result"]
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert result.reply.content == f"{COST_REPLY}\n\n{WORK_CATEGORY_QUESTION}"
