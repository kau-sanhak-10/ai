"""C-07·C-09: 배관 소음을 접수하고 고객이 쓴 대상 이름으로 작업 유형을 묻는다."""

import asyncio

import pytest

from app.intake.contracts import ExistingField, Photo
from app.intake.graph import build_workflow
from app.intake.rules import load_rules
from app.intake.symptom_rules import is_specific_symptom, pipe_noise_target
from app.intake.work_category_rules import (
    INSPECTION_SUGGESTION,
    PIPE_NOISE_WORK_QUESTION,
    WORK_CATEGORY_RETRY_QUESTIONS,
)
from tests.test_chat_flow_unclear_and_suggestion import GREETING, chat
from tests.test_intake_graph import FakeProvider, run


def noise_request(text="파이프에서 이상한 소리가 나요", **kwargs):
    req = chat(("AI", GREETING), ("CUSTOMER", text), **kwargs)
    req.fields = []
    return req


@pytest.mark.parametrize(
    "text,target",
    [
        ("파이프에서 이상한 소리가 나요", "파이프"),
        ("배관에서 이상한 소리가 나요.", "배관"),
        ("배관에서는 이상한 소리가 나네요", "배관"),
        ("파이프 쪽에서 소음이 계속 나요", "파이프"),
        ("배관에서 소음이 납니다", "배관"),
        ("파이프에서 큰 소리가 들려요", "파이프"),
    ],
)
def test_present_noise_report_is_a_specific_symptom(text, target):
    assert pipe_noise_target(text) == target
    assert is_specific_symptom(text)


@pytest.mark.parametrize(
    "text",
    [
        "파이프에서 이상한 소리가 안 나요",
        "파이프에서 이상한 소리가 나는 건 아니에요",
        "파이프에서 이상한 소리가 나는지 모르겠어요",
        "파이프에서 이상한 소리가 나요?",
        "파이프에서 이상한 소리가 나면 어떡하죠?",
        "파이프에서 이상한 소리가 났어요",
        "'파이프에서 이상한 소리가 나요'라는 예문이에요",
        "휴대폰에서 이상한 소리가 나요",
        "배관 사진 보낼까요?",
    ],
)
def test_other_contexts_do_not_become_current_noise_reports(text):
    assert pipe_noise_target(text) is None
    assert not is_specific_symptom(text)


@pytest.mark.parametrize("target", ["배관", "파이프"])
@pytest.mark.parametrize("extracted", [None, "original", "배관에서 소음이 나요"])
def test_noise_report_keeps_original_and_asks_work_type(target, extracted):
    text = f"{target}에서 이상한 소리가 나요"
    req = noise_request(text)
    observations = (
        []
        if extracted is None
        else [
            dict(
                fieldKey="symptom",
                value=text if extracted == "original" else extracted,
                source="CUSTOMER",
                evidence={"messageId": 101},
                observedText=text,
            )
        ]
    )
    # 수리로 추측한 모델 출력도 고객의 작업 선택이 없으면 확정하지 않는다.
    result = run(req, FakeProvider(text_facts=observations))
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.workCategory.status == "UNCONFIRMED"
    assert not result.conflicts
    assert result.facts[0].value == text
    assert result.facts[0].status == "CONFIRMED"
    assert result.facts[0].evidence.messageId == 101
    assert (
        result.reply.content == f"{target}에서 이상한 소리가 나는군요. {PIPE_NOISE_WORK_QUESTION}\n"
        "가능하시다면 보일러 본체(모델명 스티커)와 소리가 나는 "
        f"{target} 부분 사진도 함께 보내주세요."
    )


@pytest.mark.parametrize(
    "answer,category", [("몰라요", None), ("잘 모르겠어요", None), ("수리요", "REPAIR")]
)
def test_work_answer_after_noise_photo_request_does_not_require_photos(answer, category):
    req = noise_request()
    first = run(req, FakeProvider(work_category=None))
    req.fields = [
        ExistingField(
            fieldKey="symptom",
            value=first.facts[0].value,
            source="CUSTOMER",
            status="CONFIRMED",
            messageId=101,
        )
    ]
    message = req.messages[-1]
    req.messages.extend(
        [
            message.model_copy(
                update={"messageId": 102, "sender": "AI", "content": first.reply.content}
            ),
            message.model_copy(update={"messageId": 103, "content": answer}),
        ]
    )
    req.askCounts = {"work_category": 0}
    result = run(req, FakeProvider(work_category=category))
    if category is None:
        assert result.nextAction.targetFieldKeys == ["work_category"]
        assert result.reply.content == INSPECTION_SUGGESTION
    else:
        assert result.nextAction.action == "CHECK_SCHEDULE"


def test_noise_report_does_not_repeat_initial_work_question_on_retry():
    req = noise_request(ask_counts={"work_category": 0})
    result = run(req, FakeProvider(work_category=None))
    assert result.reply.content == WORK_CATEGORY_RETRY_QUESTIONS[0]


def test_confirmed_work_still_proceeds_to_schedule():
    req = noise_request()
    req.messages.insert(
        0,
        req.messages[-1].model_copy(update={"messageId": 99, "content": "수리해주세요"}),
    )
    result = run(req, FakeProvider(work_category="REPAIR"))
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert PIPE_NOISE_WORK_QUESTION not in result.reply.content


def test_noise_does_not_override_safety_handoff():
    result = run(noise_request(), FakeProvider(safety=True))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.nextAction.ruleReason == "SAFETY"
    assert PIPE_NOISE_WORK_QUESTION not in result.reply.content


def test_noise_does_not_overwrite_owner_symptom_or_skip_conflict_question():
    req = noise_request()
    req.fields = [
        ExistingField(
            fieldKey="symptom", value="온수가 안 나와요", source="OWNER", status="CONFIRMED"
        )
    ]
    result = run(req, FakeProvider(work_category=None))
    assert not result.facts
    assert [c.fieldKey for c in result.conflicts] == ["symptom"]
    assert result.nextAction.targetFieldKeys == ["symptom"]
    assert PIPE_NOISE_WORK_QUESTION not in result.reply.content


def repeated_noise_request(original, repeated, source="CUSTOMER"):
    req = chat(
        ("AI", GREETING),
        ("CUSTOMER", original),
        ("AI", PIPE_NOISE_WORK_QUESTION),
        ("CUSTOMER", repeated),
        ask_counts={"work_category": 0},
    )
    req.fields = [
        ExistingField(
            fieldKey="symptom",
            value=original,
            source=source,
            status="CONFIRMED",
            messageId=101,
            photoId=56 if source == "PHOTO" else None,
        )
    ]
    if source == "PHOTO":
        req.photos = [Photo(photoId=56, messageId=101, imageUrl="https://example.org/photo.jpg")]
    return req


@pytest.mark.parametrize("target", ["배관", "파이프"])
@pytest.mark.parametrize("reverse", [False, True])
def test_equivalent_customer_noise_reports_keep_work_question(target, reverse):
    original, repeated = f"{target}에서 이상한 소리가 나요", f"{target}에서 소음이 나요"
    if reverse:
        original, repeated = repeated, original
    req = repeated_noise_request(original, repeated)
    result = run(req, FakeProvider(work_category=None))
    assert not result.conflicts
    assert result.facts[0].value == repeated
    assert result.facts[0].source == "CUSTOMER"
    assert result.facts[0].evidence.messageId == 103
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.reply.content == WORK_CATEGORY_RETRY_QUESTIONS[0]


@pytest.mark.parametrize("source", ["OWNER", "PHOTO"])
def test_equivalent_noise_does_not_override_non_customer_sources(source):
    req = repeated_noise_request(
        "파이프에서 이상한 소리가 나요", "파이프에서 소음이 나요", source=source
    )
    result = run(req, FakeProvider(work_category=None))
    assert not result.facts
    assert [c.fieldKey for c in result.conflicts] == ["symptom"]
    assert result.nextAction.targetFieldKeys == ["symptom"]


@pytest.mark.parametrize(
    "original,repeated,merged",
    [
        (
            "파이프에서 이상한 소리가 나요",
            "배관에서 소음이 나요",
            "파이프에서 이상한 소리가 나요, 배관에서 소음이 나요",
        ),
        (
            "파이프에서 이상한 소리가 나요",
            "난방이 안 돼요",
            "난방이 안 돼요, 파이프에서 이상한 소리가 나요",
        ),
        (
            "파이프에서 이상한 소리가 나요. 온수가 안 나와요",
            "파이프에서 소음이 나요",
            "파이프에서 이상한 소리가 나요. 온수가 안 나와요, 파이프에서 소음이 나요",
        ),
    ],
)
def test_different_or_mixed_symptoms_are_preserved_as_additions(original, repeated, merged):
    req = repeated_noise_request(original, repeated)
    result = run(req, FakeProvider(work_category=None))
    # 같은 소음의 재설명은 아니지만, 모순 없는 추가 증상은 develop의 병합 정책을 따른다.
    assert pipe_noise_target(original) != pipe_noise_target(repeated)
    assert result.conflicts == []
    assert len(result.facts) == 1
    fact = result.facts[0]
    assert fact.fieldKey == "symptom"
    assert fact.status == "CONFIRMED"
    assert fact.source == "CUSTOMER"
    assert fact.value == merged
    assert fact.evidence.messageId == 103
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.reply.content == WORK_CATEGORY_RETRY_QUESTIONS[0]


def test_contradicting_heating_report_with_noise_still_requires_confirmation():
    repeated = "난방은 잘 돼요. 파이프에서 소음이 나요"
    req = repeated_noise_request("난방이 안 돼요. 파이프에서 이상한 소리가 나요", repeated)
    result = run(
        req,
        FakeProvider(
            work_category=None,
            text_facts=[
                dict(
                    fieldKey="symptom",
                    value=repeated,
                    source="CUSTOMER",
                    evidence={"messageId": 103},
                    observedText=repeated,
                )
            ],
        ),
    )
    assert [c.fieldKey for c in result.conflicts] == ["symptom"]
    assert result.nextAction.targetFieldKeys == ["symptom"]
    assert result.facts == []


def test_async_extraction_uses_the_same_noise_fallback():
    class AsyncProvider(FakeProvider):
        async def aextract_message(self, messages):
            return self.extract_message(messages)

    req = noise_request()
    graph = build_workflow(AsyncProvider(work_category=None), load_rules(), asynchronous=True)
    result = asyncio.run(graph.ainvoke({"request": req, "observations": []}))["result"]
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert (
        result.reply.content == f"파이프에서 이상한 소리가 나는군요. {PIPE_NOISE_WORK_QUESTION}\n"
        "가능하시다면 보일러 본체(모델명 스티커)와 소리가 나는 파이프 부분 사진도 함께 보내주세요."
    )
