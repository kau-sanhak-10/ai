"""C-07·C-09: 타 설비 요청을 보일러 수리로 접수하지 않는다."""

import asyncio
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.intake.contracts import IntentEvidence, Photo
from app.intake.graph import build_workflow
from app.intake.providers import ModelOutput
from app.intake.rules import load_rules
from app.intake.service_scope_rules import (
    UNSUPPORTED_SERVICE_REASON,
    UNSUPPORTED_SERVICE_REPLY,
    is_unsupported_service,
)
from app.main import create_app
from tests.bedrock_fakes import sdk_client, sdk_session
from tests.test_chat_flow_unclear_and_suggestion import GREETING, chat
from tests.test_intake_graph import FakeProvider, run


class ScopeProvider(FakeProvider):
    def __init__(self, *, outside=False, **kwargs):
        super().__init__(**kwargs)
        self.outside = outside

    def extract_message(self, messages):
        raw = super().extract_message(messages)
        if self.outside:
            raw.unsupportedServiceEvidence = IntentEvidence(
                messageId=messages[-1].messageId, observedText=messages[-1].content
            )
        return raw


@pytest.mark.parametrize(
    "text",
    [
        "보일러 말고 에어컨 수리도 되나요?",
        "보일러 수리는 안 하고 에어컨 수리해주세요",
        "보일러는 정상인데 에어컨 수리하고 싶어요",
        "에어컨 수리하고 싶어요",
        "에어컨 난방이 안돼요",
        "냉장고도 고쳐주세요",
        "세탁기 설치해주세요",
        "도어락 교체 가능해요?",
    ],
)
@pytest.mark.parametrize("category", [None, "REPAIR"])
def test_other_equipment_only_gets_scope_guidance_without_more_boiler_questions(text, category):
    req = chat(("AI", GREETING), ("CUSTOMER", text), ask_counts={"symptom": 2, "work_category": 2})
    result = run(req, ScopeProvider(work_category=category))
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert result.nextAction.reason == UNSUPPORTED_SERVICE_REASON
    assert result.nextAction.targetFieldKeys == []
    assert result.reply.content == UNSUPPORTED_SERVICE_REPLY
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.facts == []
    assert result.conflicts == []
    assert req.askCounts == {"symptom": 2, "work_category": 2}
    assert "unsupportedServiceEvidence" not in result.model_dump()


def test_unsupported_request_does_not_save_wrong_facts_or_analyze_photos():
    req = chat(("CUSTOMER", "에어컨 전원이 안 나와요. 수리해주세요"))
    req.photos = [Photo(photoId=56, messageId=100, imageUrl="https://example.org/aircon.jpg")]
    provider = ScopeProvider(
        text_facts=[
            dict(
                fieldKey="symptom",
                value="전원이 안 나와요",
                source="CUSTOMER",
                evidence={"messageId": 100},
            )
        ],
    )
    result = run(req, provider)
    assert result.facts == []
    assert provider.image_calls == 0
    assert result.reply.content == UNSUPPORTED_SERVICE_REPLY


@pytest.mark.parametrize(
    "text",
    [
        "보일러가 안돼요",
        "방이 좀 추워요",
        "난방이 안돼요",
        "온수가 안나와요",
        "조절기 화면이 안나와요",
        "배관에서 이상한 소리가 나요",
        "분배기 교체하고 싶어요",
        "전원이 안 들어와요",
        "에어컨 말고 보일러 수리해주세요",
        "에어컨 수리는 필요없어요",
        "네",
        "몰라요",
        "수리요",
        "수리하고 싶어요",
        "교체요",
        "ATV-240N",
        "비용은 얼마예요?",
    ],
)
def test_boiler_context_and_denied_other_service_are_protected_from_wrong_model_flags(text):
    req = chat(("CUSTOMER", text))
    raw = ScopeProvider(outside=True).extract_message(req.messages)
    assert not is_unsupported_service(req, raw)


@pytest.mark.parametrize("mode", ["valid", "stale", "partial", "invented"])
def test_model_scope_evidence_must_cover_the_whole_latest_message(mode):
    req = chat(("CUSTOMER", "엘리베이터도 수리해 주시나요?"))
    raw = ScopeProvider(work_category=None).extract_message(req.messages)
    raw.unsupportedServiceEvidence = IntentEvidence(
        messageId=99 if mode == "stale" else 100,
        observedText={
            "valid": req.messages[-1].content,
            "stale": req.messages[-1].content,
            "partial": "수리해 주시나요?",
            "invented": "가구 조립을 원해요",
        }[mode],
    )
    assert is_unsupported_service(req, raw) is (mode == "valid")


def test_unknown_equipment_uses_valid_model_scope_evidence():
    req = chat(("AI", GREETING), ("CUSTOMER", "엘리베이터도 수리해 주시나요?"))
    result = run(req, ScopeProvider(outside=True))
    assert result.reply.content == UNSUPPORTED_SERVICE_REPLY
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"


@pytest.mark.parametrize("past_request", ["에어컨 수리해주세요", "엘리베이터 수리해주세요"])
def test_past_outside_work_is_not_reused_as_new_boiler_work_selection(past_request):
    req = chat(
        ("CUSTOMER", past_request),
        ("AI", UNSUPPORTED_SERVICE_REPLY),
        ("CUSTOMER", "보일러에서 온수가 안나와요"),
    )
    req.fields = []
    result = run(
        req,
        ScopeProvider(
            text_facts=[
                dict(
                    fieldKey="symptom",
                    value="온수가 안나와요",
                    observedText="온수가 안나와요",
                    source="CUSTOMER",
                    evidence={"messageId": 102},
                ),
                dict(
                    fieldKey="model",
                    value="OUTSIDE-MODEL",
                    source="CUSTOMER",
                    observedText=past_request,
                    evidence={"messageId": 100},
                ),
            ],
        ),
    )
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert all(f.fieldKey != "model" for f in result.facts)


def test_mixed_boiler_and_other_equipment_only_uses_boiler_work_selection():
    req = chat(("CUSTOMER", "보일러에서 온수가 안나와요. 에어컨도 수리해주세요"))
    req.fields = []
    result = run(
        req,
        ScopeProvider(
            text_facts=[
                dict(
                    fieldKey="symptom",
                    value="온수가 안나와요",
                    observedText="온수가 안나와요",
                    source="CUSTOMER",
                    evidence={"messageId": 100},
                ),
                dict(
                    fieldKey="model",
                    value="AIRCON-100",
                    observedText="에어컨도 수리해주세요",
                    source="CUSTOMER",
                    evidence={"messageId": 100},
                ),
            ]
        ),
    )
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.workCategory.status == "UNCONFIRMED"
    assert [f.fieldKey for f in result.facts] == ["symptom"]
    assert result.reply.content.startswith(UNSUPPORTED_SERVICE_REPLY)


def test_prior_boiler_selection_is_not_lost_when_another_customer_message_follows():
    req = chat(
        ("CUSTOMER", "보일러 수리해주세요"),
        ("CUSTOMER", "엘리베이터도 수리해주세요"),
        ("AI", UNSUPPORTED_SERVICE_REPLY),
        ("CUSTOMER", "보일러에서 온수가 안나와요"),
    )
    result = run(req, ScopeProvider())
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "CHECK_SCHEDULE"


def test_mixed_request_can_continue_with_an_explicit_boiler_repair():
    req = chat(("CUSTOMER", "보일러 수리해주세요. 에어컨도 수리해주세요"))
    result = run(req, ScopeProvider())
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "CHECK_SCHEDULE"
    assert result.reply.content.startswith(UNSUPPORTED_SERVICE_REPLY)


def test_cost_followup_after_unsupported_equipment_keeps_scope_instead_of_quoting_prices():
    req = chat(("AI", UNSUPPORTED_SERVICE_REPLY), ("CUSTOMER", "비용은 얼마예요?"))
    result = run(req, ScopeProvider())
    assert result.reply.content == UNSUPPORTED_SERVICE_REPLY
    assert result.nextAction.reason == UNSUPPORTED_SERVICE_REASON


def test_explicit_boiler_cost_question_can_return_from_an_outside_service_discussion():
    req = chat(("AI", UNSUPPORTED_SERVICE_REPLY), ("CUSTOMER", "보일러 출장비는 얼마예요?"))
    req.fields = []
    result = run(req, ScopeProvider())
    assert result.nextAction.action == "ANSWER_SIDE_QUESTION"
    assert "정확한 비용" in result.reply.content
    assert "현재 어떤 불편" in result.reply.content
    assert UNSUPPORTED_SERVICE_REPLY not in result.reply.content


@pytest.mark.parametrize("safety", [False, True])
def test_safety_and_explicit_contact_remain_priorities(safety):
    text = "에어컨 수리해주세요" if safety else "에어컨 수리 문의인데 사장님과 통화하고 싶어요"
    req = chat(("CUSTOMER", text))
    result = run(req, ScopeProvider(safety=safety))
    assert result.nextAction.action == "ESCALATE_TO_OWNER"
    if safety:
        assert result.nextAction.ruleReason == "SAFETY"


def test_async_scope_response_uses_the_same_guard():
    class Provider(ScopeProvider):
        async def aextract_message(self, messages):
            return self.extract_message(messages)

    req = chat(("CUSTOMER", "보일러 말고 에어컨 수리도 되나요?"))
    graph = build_workflow(Provider(), load_rules(), asynchronous=True)
    result = asyncio.run(graph.ainvoke({"request": req, "observations": []}))["result"]
    assert result.reply.content == UNSUPPORTED_SERVICE_REPLY


def test_bedrock_api_scope_field_is_internal_and_uses_one_model_call(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "scope-test-key")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "scope-test-model")
    req = chat(("CUSTOMER", "엘리베이터 수리해주세요"))
    client = sdk_client(
        ModelOutput(
            unsupportedServiceEvidence=IntentEvidence(
                messageId=100,
                observedText=req.messages[-1].content,
            )
        )
    )
    with patch("boto3.session.Session", return_value=sdk_session(client)):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "scope-test-key"},
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["reply"]["content"] == UNSUPPORTED_SERVICE_REPLY
    assert "unsupportedServiceEvidence" not in result
    client.converse.assert_called_once()
