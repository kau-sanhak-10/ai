"""LLM 의도 오분류 방어: 프롬프트 수정 없이 명시 요청과 일반 문의를 구분."""

import pytest

from app.intake.contracts import (
    AnalyzeRequest,
    CategoryDecision,
    IntentEvidence,
    RawObservation,
    Safety,
    Understanding,
)
from app.intake.graph import build_workflow
from app.intake.intent_rules import normalize_customer_intent
from app.intake.rules import load_rules


def test_vague_boiler_failure_is_not_owner_request():
    assert (
        normalize_customer_intent("ASK_OWNER", "보일러가 고장 났어요.", has_observations=True)
        == "ANSWER"
    )


def test_manufacturer_conflict_is_not_owner_request():
    assert (
        normalize_customer_intent(
            "ASK_OWNER",
            "경동나비엔 보일러인데 온수가 안 나와요. 수리받고 싶어요.",
            has_observations=True,
        )
        == "ANSWER"
    )


def test_explicit_owner_request_still_handoffs():
    assert (
        normalize_customer_intent("OTHER", "사장님과 직접 상담하고 싶어요.", has_observations=False)
        == "ASK_OWNER"
    )
    assert (
        normalize_customer_intent("ANSWER", "상담원 연결해 주세요.", has_observations=False)
        == "ASK_OWNER"
    )


def test_explicit_callback_still_handoffs():
    assert normalize_customer_intent("OTHER", "전화 주세요.", has_observations=False) == "CALLBACK"
    assert (
        normalize_customer_intent(
            "ANSWER", "나중에 다시 연락 부탁드립니다.", has_observations=False
        )
        == "CALLBACK"
    )


def test_mention_of_old_call_does_not_handoff():
    assert (
        normalize_customer_intent(
            "ASK_OWNER", "사장님과 통화했어요. 온수가 안 나와요.", has_observations=True
        )
        == "ANSWER"
    )


def test_no_evidence_of_direct_request_and_no_facts():
    assert normalize_customer_intent("CALLBACK", "안녕하세요.", has_observations=False) == "OTHER"


def test_other_intents_remain_unchanged():
    assert (
        normalize_customer_intent("BOOK", "방문 예약하고 싶어요.", has_observations=False) == "BOOK"
    )
    assert normalize_customer_intent("ANSWER", "난방이 안 돼요.", has_observations=True) == "ANSWER"


@pytest.mark.parametrize(
    "text, intent",
    [
        ("사장님과 상담해주셨으면 해요.", "ASK_OWNER"),
        ("사장님과 통화했으면 좋겠어요.", "ASK_OWNER"),
        ("담당자와 연결해 주셨으면 합니다.", "ASK_OWNER"),
        ("전화해주셨으면 좋겠어요.", "CALLBACK"),
        ("연락 주셨으면 해요.", "CALLBACK"),
    ],
)
@pytest.mark.parametrize("grounded", [False, True])
def test_current_wish_is_not_rejected_as_past_history(text, intent, grounded):
    assert (
        normalize_customer_intent(
            intent if grounded else "OTHER",
            text,
            has_observations=False,
            evidence=IntentEvidence(messageId=129, observedText=text) if grounded else None,
            message_id=129,
        )
        == intent
    )


@pytest.mark.parametrize(
    "text",
    [
        "그건 잘 모르겠어서 사장님이 와서 확인해주셨으면해요.",
        "작업 종류는 잘 모르겠어요. 사장님이 와서 확인해 주세요.",
        "수리인지 교체인지 모르겠는데 기사님이 보고 판단해 주세요.",
        "제가 판단하기 어려워요. 전문가가 살펴봐 주셨으면 해요.",
    ],
)
@pytest.mark.parametrize("grounded", [False, True])
def test_uncertain_work_can_be_delegated_to_a_person(text, grounded):
    assert (
        normalize_customer_intent(
            "ASK_OWNER" if grounded else "ANSWER",
            text,
            has_observations=False,
            evidence=IntentEvidence(messageId=129, observedText=text) if grounded else None,
            message_id=129,
        )
        == "ASK_OWNER"
    )


@pytest.mark.parametrize(
    "text",
    [
        "사장님이 와서 수리해 주세요.",
        "보일러 점검을 받고 싶어요.",
        "잘 모르겠으니 방문 예약하고 싶어요.",
        "잘 모르겠지만 사장님이 와서 수리해 주세요.",
        "잘 모르겠어요.",
        "사장님이 와서 확인해 주세요.",
        "잘 모르겠지만 제가 직접 확인해 볼게요.",
        "잘 모르겠지만 사장님이 와서 확인하지 마세요.",
        "잘 모르겠지만 사장님이 와서 확인해주지 않으셔도 돼요.",
        "잘 모르겠어요. 사장님이 어제 와서 확인해주셨습니다.",
        "사장님과 어제 통화했어요. 오늘은 연락하지 마세요.",
        "전화해주셨으면 좋겠다고 어제 말씀드렸어요.",
        '안내문에 "전화해주셨으면 좋겠어요"라고 적혀 있어요.',
    ],
)
def test_visits_refusals_and_reported_wishes_do_not_force_handoff(text):
    assert (
        normalize_customer_intent(
            "ASK_OWNER",
            text,
            has_observations=True,
            evidence=IntentEvidence(messageId=129, observedText=text),
            message_id=129,
        )
        == "ANSWER"
    )


# 아래 테스트는 실제 LangGraph의 nextAction까지 확인한다. 외부 LLM 호출은 없다.
class MisclassifyingProvider:
    model = "fake-misclassified-intent"
    input_tokens = 0
    output_tokens = 0

    def __init__(self, *, intent: str, category: str | None, facts: list[tuple[str, str]]):
        self.intent = intent
        self.category = category
        self.facts = facts

    def extract_message(self, messages):
        latest = messages[-1]
        return Understanding(
            observations=[
                RawObservation(
                    fieldKey=key,
                    value=value,
                    source="CUSTOMER",
                    evidence={"messageId": latest.messageId},
                    observedText=value,
                )
                for key, value in self.facts
            ],
            intent=self.intent,
            workCategory=CategoryDecision(
                value=self.category,
                status="CONFIRMED" if self.category is not None else "UNCONFIRMED",
            ),
            safety=Safety(flag=False, reasons=[]),
        )

    def analyze_image(self, photo):
        raise AssertionError("문자-only 테스트에서 사진 분석은 호출되면 안 됩니다")


def _request(message: str, *, existing: list[dict] | None = None):
    return AnalyzeRequest.model_validate(
        {
            "requestId": "intent-rule-test-1",
            "inquiryId": 101,
            "ownerId": 7,
            "inputVersion": 1,
            "handlerMode": "AI",
            "safetyFlag": False,
            "business": {"activeWorkCategories": ["REPAIR"], "autoBookingEnabled": True},
            "fields": existing or [],
            "askCounts": {},
            "messages": [
                {
                    "messageId": 900,
                    "sender": "CUSTOMER",
                    "content": message,
                    "createdAt": "2026-10-30",
                }
            ],
            "photos": [],
        }
    )


def test_graph_ambiguous_symptom_asks_more_instead_of_owner():
    provider = MisclassifyingProvider(
        intent="ASK_OWNER",
        category=None,
        facts=[("symptom", "보일러가 고장 났어요.")],
    )
    result = build_workflow(provider, load_rules()).invoke(
        {"request": _request("보일러가 고장 났어요."), "observations": []}
    )["result"]
    assert result.intent == "ANSWER"
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["symptom"]


def test_graph_conflict_asks_reconfirmation_instead_of_owner():
    provider = MisclassifyingProvider(
        intent="ASK_OWNER",
        category="REPAIR",
        facts=[("manufacturer", "경동나비엔"), ("symptom", "온수가 안 나와요")],
    )
    request = _request(
        "경동나비엔 보일러인데 온수가 안 나와요. 수리받고 싶어요.",
        existing=[
            {
                "fieldKey": "manufacturer",
                "value": "귀뚜라미",
                "source": "CUSTOMER",
                "status": "CONFIRMED",
            }
        ],
    )
    result = build_workflow(provider, load_rules()).invoke(
        {"request": request, "observations": []}
    )["result"]
    assert result.intent == "ANSWER"
    assert result.nextAction.action == "ASK_MORE_INFO"
    assert result.nextAction.targetFieldKeys == ["manufacturer"]
    assert result.conflicts[0].fieldKey == "manufacturer"


def test_graph_explicit_direct_contact_still_handoffs():
    provider = MisclassifyingProvider(intent="OTHER", category=None, facts=[])
    request = _request("사장님과 직접 상담하고 싶어요.")
    result = build_workflow(provider, load_rules()).invoke(
        {"request": request, "observations": []}
    )["result"]
    assert result.intent == "ASK_OWNER"
    assert result.nextAction.action == "ESCALATE_TO_OWNER"


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("model_intent", ["OTHER", "ASK_OWNER"])
def test_dev_work_choice_delegation_handoffs_without_repeating_category(automatic, model_intent):
    provider = MisclassifyingProvider(intent=model_intent, category=None, facts=[])
    request = _request(
        "그건 잘 모르겠어서 사장님이 와서 확인해주셨으면해요.",
        existing=[
            {
                "fieldKey": "manufacturer",
                "value": "귀뚜라미",
                "source": "CUSTOMER",
                "status": "CONFIRMED",
            },
            {
                "fieldKey": "symptom",
                "value": "따뜻한 물이 안 나옴",
                "source": "CUSTOMER",
                "status": "CONFIRMED",
            },
        ],
    )
    request.business.autoBookingEnabled = automatic
    request.inputVersion = 3
    request.askCounts = {"symptom": 0, "work_category": 0}
    request.messages = [
        request.messages[0].model_copy(
            update={"messageId": 125, "content": "귀뚜라미 보일러가 고장났어요."}
        ),
        request.messages[0].model_copy(
            update={"messageId": 126, "sender": "AI", "content": "어떤 증상인가요?"}
        ),
        request.messages[0].model_copy(
            update={"messageId": 127, "content": "따뜻한 물이 안나와요."}
        ),
        request.messages[0].model_copy(
            update={"messageId": 128, "sender": "AI", "content": "어떤 작업을 원하시나요?"}
        ),
        request.messages[0].model_copy(update={"messageId": 129}),
    ]
    before = request.model_dump()
    result = build_workflow(provider, load_rules()).invoke(
        {"request": request, "observations": []}
    )["result"]
    assert result.intent == "ASK_OWNER"
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    assert result.nextAction.reason == "고객이 직접 연결 또는 회신을 요청함"
    assert result.nextAction.targetFieldKeys == []
    assert result.workCategory.status == "UNCONFIRMED"
    assert "어떤 작업" not in result.reply.content
    assert result.facts == []
    assert result.inputVersion == 3
    assert result.ruleVersion == "rules-ai05-v5"
    assert result.promptVersion == "intake-ai05-v5"
    assert request.model_dump() == before


def test_earlier_delegation_does_not_override_latest_customer_correction():
    request = _request("아니요. 사장님 연결은 필요 없고 수리 예약하고 싶어요.")
    request.messages.insert(
        0,
        request.messages[0].model_copy(
            update={"messageId": 899, "content": "잘 모르겠으니 사장님이 와서 확인해 주세요."}
        ),
    )
    request.fields = _request(
        "온수가 안 나와요.",
        existing=[
            {
                "fieldKey": "symptom",
                "value": "온수가 안 나옴",
                "source": "CUSTOMER",
                "status": "CONFIRMED",
            }
        ],
    ).fields
    result = build_workflow(
        MisclassifyingProvider(intent="ASK_OWNER", category="REPAIR", facts=[]), load_rules()
    ).invoke({"request": request, "observations": []})["result"]
    assert result.intent == "OTHER"
    assert result.nextAction.action == "CHECK_SCHEDULE"
