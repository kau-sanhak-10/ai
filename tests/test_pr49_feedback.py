"""PR #49: 종료 뒤 비용 질문, 업무 범위, 정규화 증상, 작업 희망의 회귀 검증."""

import pytest

from app.intake.contracts import CategoryDecision, ExistingField
from app.intake.cost_rules import COST_REPLY
from app.intake.graph import (
    AUTO_BOOKING_OFF_REPLY,
    OWNER_CHECK_REPLY,
    OWNER_INTAKE_GUIDANCE,
    WORK_ESCALATION_REPLY,
)
from app.intake.service_scope_rules import UNSUPPORTED_SERVICE_REPLY
from app.intake.unclear_rules import UNCLEAR_ESCALATION_REPLY
from app.intake.work_category_rules import (
    INSPECTION_REPAIR_QUESTION,
    INSPECTION_SUGGESTION,
    VISIT_PURPOSE_QUESTION,
    normalize_work_category,
)
from tests.test_chat_flow_unclear_and_suggestion import chat
from tests.test_cost_questions import append_turn
from tests.test_intake_graph import FakeProvider, payload, run
from tests.test_service_scope import ScopeProvider
from tests.test_visit_purpose_followup import visit_request


@pytest.mark.parametrize(
    "stop_reply",
    [
        OWNER_CHECK_REPLY,
        WORK_ESCALATION_REPLY,
        AUTO_BOOKING_OFF_REPLY,
        UNCLEAR_ESCALATION_REPLY,
        "지금은 증상을 확인하기 어려워 사장님 확인이 필요해요. "
        "남겨주신 내용을 바탕으로 상담을 이어가 주세요.",
    ],
)
@pytest.mark.parametrize("prefix", ["", "설명서에서 확인한 안내입니다.\n\n"])
def test_cost_after_owner_stop_with_intake_guidance_does_not_repeat_it(stop_reply, prefix):
    previous = f"{prefix}{stop_reply}\n\n{OWNER_INTAKE_GUIDANCE}"
    req = chat(("AI", previous), ("CUSTOMER", "출장비 얼마예요?"), automatic=False)
    result = run(req, FakeProvider(work_category=None))
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert result.nextAction.targetFieldKeys == []
    assert result.reply.content == COST_REPLY


def test_cost_after_non_owner_stop_preserves_the_existing_intake_guidance():
    req = chat(
        ("AI", f"접수 내용을 확인했어요.\n\n{OWNER_INTAKE_GUIDANCE}"),
        ("CUSTOMER", "비용은 얼마예요?"),
        automatic=False,
    )
    result = run(req, FakeProvider(work_category=None))
    assert result.reply.content == f"{COST_REPLY}\n\n{OWNER_INTAKE_GUIDANCE}"


def test_cost_after_an_actual_auto_booking_off_handoff_only_answers_cost():
    req = chat(("AI", INSPECTION_SUGGESTION), ("CUSTOMER", "네"), automatic=False)
    handed_off = run(req, FakeProvider(work_category=None))
    assert handed_off.nextAction.action == "ESCALATE_TO_OWNER"
    assert handed_off.reply.content.endswith(OWNER_INTAKE_GUIDANCE)
    append_turn(req, handed_off, "비용은 얼마예요?")
    assert run(req, FakeProvider(work_category=None)).reply.content == COST_REPLY


def add_confirmed_manual_fields(req):
    req.fields.extend(
        ExistingField(fieldKey=key, value=value, source="CUSTOMER", status="CONFIRMED")
        for key, value in (
            ("manufacturer", "KD_NAVIEN"),
            ("model", "NCB353-22K"),
            ("error_code", "03"),
        )
    )


@pytest.mark.parametrize(
    "outside,text", [(True, "엘리베이터 수리해주세요"), (False, "에어컨 수리해주세요")]
)
def test_unsupported_service_and_its_cost_followup_never_receive_a_boiler_guide(outside, text):
    req = chat(("CUSTOMER", text))
    add_confirmed_manual_fields(req)
    result = run(req, ScopeProvider(outside=outside))
    assert result.reply.content == UNSUPPORTED_SERVICE_REPLY
    assert result.interpretations == []
    append_turn(req, result, "비용은 얼마예요?")
    followup = run(req, ScopeProvider())
    assert followup.reply.content == UNSUPPORTED_SERVICE_REPLY
    assert followup.interpretations == []


def test_supported_boiler_request_still_receives_its_manual_guide():
    req = chat(("CUSTOMER", "수리요"))
    add_confirmed_manual_fields(req)
    result = run(req, FakeProvider())
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert "설명서를 보면 03" in result.reply.content
    assert result.interpretations


@pytest.mark.parametrize("value", ["물샘", "누수"])
@pytest.mark.parametrize("full_quote", [False, True])
@pytest.mark.parametrize(
    "text",
    ["보일러에서 물이 새요. 에어컨도 수리해주세요", "에어컨도 수리해주세요. 보일러에서 물이 새요."],
)
def test_normalized_water_leak_is_preserved_only_with_its_boiler_evidence(value, full_quote, text):
    req = payload()
    req.messages[-1].content = text
    result = run(
        req,
        FakeProvider(
            work_category=None,
            text_facts=[
                dict(
                    fieldKey="symptom",
                    value=value,
                    source="CUSTOMER",
                    observedText=text if full_quote else "물이 새요",
                    evidence={"messageId": 900},
                )
            ],
        ),
    )
    assert [(fact.fieldKey, fact.value) for fact in result.facts] == [("symptom", value)]
    assert result.nextAction.targetFieldKeys == ["work_category"]


@pytest.mark.parametrize(
    "text,value,quote",
    [
        ("보일러에서 물이 새요. 에어컨 수리해주세요", "에어컨 물샘", "물이 새요"),
        ("보일러 온수가 안나와요. 에어컨에서 물이 새요", "물샘", "물이 새요"),
        ("보일러 온수가 안나와요. 에어컨 수리해주세요", "물샘", None),
        ("보일러에서 물이 새는지는 몰라요. 에어컨 수리해주세요", "물샘", None),
    ],
)
def test_normalized_leak_does_not_create_unsupported_or_uncertain_boiler_facts(text, value, quote):
    req = payload()
    req.messages[-1].content = text
    result = run(
        req,
        FakeProvider(
            work_category=None,
            text_facts=[
                dict(
                    fieldKey="symptom",
                    value=value,
                    source="CUSTOMER",
                    observedText=quote or text,
                    evidence={"messageId": 900},
                )
            ],
        ),
    )
    assert result.facts == []


@pytest.mark.parametrize("question", [INSPECTION_REPAIR_QUESTION, VISIT_PURPOSE_QUESTION])
@pytest.mark.parametrize(
    "text,category",
    [
        ("'수리하고 싶어요.'라는 예문이에요", "REPAIR"),
        ("“점검받고 싶어요.”라는 예문이에요", "INSPECTION"),
        ("수리하고 싶다고 했어요", "REPAIR"),
        ("점검받고 싶어요 라는 문구예요", "INSPECTION"),
        ("점검받고 싶어요라고 하진 않았어요", "INSPECTION"),
    ],
)
def test_quoted_or_reported_work_does_not_bypass_clarification(question, text, category):
    req = visit_request(text, previous_question=question)
    result = run(req, FakeProvider(work_category=category))
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.action != "CHECK_SCHEDULE"
    normalized = normalize_work_category(
        CategoryDecision(value=category, status="CONFIRMED"), [req.messages[-1]]
    )
    assert normalized.status == "UNCONFIRMED"


@pytest.mark.parametrize("question", [INSPECTION_REPAIR_QUESTION, VISIT_PURPOSE_QUESTION])
@pytest.mark.parametrize("suffix", ["감사합니다", "내일 가능할까요?"])
@pytest.mark.parametrize(
    "wish,category", [("점검받고 싶어요", "INSPECTION"), ("수리하고 싶어요", "REPAIR")]
)
def test_affirmative_wish_with_additional_text_keeps_the_confirmed_selection(
    question, suffix, wish, category
):
    req = visit_request(f"{wish} {suffix}", previous_question=question)
    result = run(req, FakeProvider(work_category=category))
    assert result.workCategory.value == category
    assert result.workCategory.status == "CONFIRMED"
    assert result.nextAction.action == "CHECK_SCHEDULE"


def test_unquoted_work_wish_with_a_quoted_error_code_remains_valid():
    req = visit_request(
        "조절기에 'E01'이 떠요. 수리하고 싶어요", previous_question=VISIT_PURPOSE_QUESTION
    )
    assert run(req, FakeProvider(work_category="REPAIR")).nextAction.action == "CHECK_SCHEDULE"


@pytest.mark.parametrize("text", ["‘수리’로 해주세요", "에러 문구가 떠서 수리하고 싶어요"])
def test_actual_work_selection_is_not_removed_as_a_quoted_or_reported_example(text):
    req = visit_request(text, previous_question=VISIT_PURPOSE_QUESTION)
    assert run(req, FakeProvider(work_category="REPAIR")).nextAction.action == "CHECK_SCHEDULE"
