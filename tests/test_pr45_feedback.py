"""PR #45: 설비별 근거·작업 선택 보존, 비동기 안전 추출, 실제 방문 요청 회귀 검증."""

import asyncio
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.intake.contracts import Photo, Safety
from app.intake.graph import build_workflow
from app.intake.intent_rules import requests_visit
from app.intake.providers import ModelOutput
from app.intake.rules import load_rules
from app.intake.service_scope_rules import UNSUPPORTED_SERVICE_REPLY
from app.intake.work_category_rules import VISIT_PURPOSE_QUESTION
from app.main import create_app
from tests.bedrock_fakes import sdk_client, sdk_session
from tests.test_intake_graph import FakeProvider, payload, run
from tests.test_visit_purpose_followup import visit_request


def request(text):
    req = payload()
    req.messages[-1].content = text
    return req


def symptom(value, quote):
    return dict(
        fieldKey="symptom",
        value=value,
        source="CUSTOMER",
        observedText=quote,
        evidence={"messageId": 900},
    )


@pytest.mark.parametrize("value", ["전원이 안 들어와요", "전원 불작동"])
def test_full_mixed_quote_is_narrowed_to_the_boiler_evidence(value):
    text = "보일러 전원이 안 들어와요. 에어컨 수리해주세요"
    req = request(text)
    graph = build_workflow(
        FakeProvider(work_category=None, text_facts=[symptom(value, text)]), load_rules()
    )
    state = graph.invoke({"request": req, "observations": []})
    result = state["result"]
    assert result.facts[0].value == value
    assert result.facts[0].evidence.messageId == 900
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert "에어컨" not in state["observations"][0].observedText
    assert state["observations"][0].observedText in text


def test_full_quote_does_not_keep_a_fact_only_supported_by_the_other_equipment():
    text = "보일러 온수가 안 나와요. 에어컨 전원이 안 들어와요. 에어컨 AS100 수리해주세요"
    req = request(text)
    result = run(
        req,
        FakeProvider(
            work_category=None,
            text_facts=[
                symptom("온수가 안 나와요", text),
                symptom("전원이 안 들어와요", text),
                dict(
                    fieldKey="model",
                    value="AS100",
                    source="CUSTOMER",
                    observedText=text,
                    evidence={"messageId": 900},
                ),
            ],
        ),
    )
    assert [(f.fieldKey, f.value) for f in result.facts] == [("symptom", "온수가 안 나와요")]
    assert result.nextAction.targetFieldKeys == ["work_category"]


def test_similar_power_symptoms_do_not_transfer_an_explicit_aircon_fact_to_the_boiler():
    text = "보일러 전원이 안 들어와요. 에어컨 전원이 안 들어와요"
    req = request(text)
    result = run(
        req,
        FakeProvider(
            work_category=None,
            text_facts=[
                symptom("전원이 안 들어와요", text),
                symptom("에어컨 전원이 안 들어와요", text),
            ],
        ),
    )
    assert [(f.fieldKey, f.value) for f in result.facts] == [("symptom", "전원이 안 들어와요")]
    assert result.conflicts == []


def test_display_report_does_not_ground_a_more_specific_power_failure():
    text = "보일러 조절기 화면이 안 나와요. 에어컨 수리해주세요"
    result = run(
        request(text), FakeProvider(work_category=None, text_facts=[symptom("전원 불작동", text)])
    )
    assert result.facts == []
    assert result.nextAction.targetFieldKeys == ["symptom"]


@pytest.mark.parametrize("with_photo", [False, True])
@pytest.mark.parametrize("safety", [False, True])
def test_async_outside_service_still_extracts_text_safety_before_skipping_photos(
    with_photo, safety
):
    class Provider(FakeProvider):
        text_calls = 0

        async def aextract_message(self, messages):
            self.text_calls += 1
            return self.extract_message(messages)

        async def aanalyze_image(self, photo):
            raise AssertionError("지원하지 않는 설비의 사진을 분석하지 않아야 합니다")

    req = request("에어컨 수리해주세요. 불꽃이 튀어요")
    if with_photo:
        req.photos = [Photo(photoId=56, messageId=900, imageUrl="https://example.org/aircon.jpg")]
    provider = Provider(safety=safety)
    graph = build_workflow(provider, load_rules(), asynchronous=True)
    result = asyncio.run(graph.ainvoke({"request": req, "observations": []}))["result"]
    assert provider.text_calls == 1
    if safety:
        assert result.safety.flag
        assert result.nextAction.action == "ESCALATE_TO_OWNER"
        assert result.nextAction.ruleReason == "SAFETY"
    else:
        assert result.reply.content == UNSUPPORTED_SERVICE_REPLY
        assert result.nextAction.action == "ANSWER_SIDE_QUESTION"


def test_api_outside_service_extracts_non_gas_safety_with_one_text_call(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "pr45-test-key")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "pr45-test-model")
    req = request("에어컨 수리해주세요. 불꽃이 튀어요")
    req.photos = [Photo(photoId=56, messageId=900, imageUrl="https://example.org/aircon.jpg")]
    client = sdk_client(ModelOutput(safety=Safety(flag=True, reasons=["불꽃 신고"])))
    with patch("boto3.session.Session", return_value=sdk_session(client)):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "pr45-test-key"},
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["safety"]["flag"] is True
    assert result["nextAction"]["ruleReason"] == "SAFETY"
    assert result["nextAction"]["action"] == "ESCALATE_TO_OWNER"
    client.converse.assert_called_once()


@pytest.mark.parametrize(
    "text",
    [
        "아무나 와서 봐주세요",
        "안으로 들어와서 봐주세요",
        "밖으로 나와서 봐주세요",
        "온수가 안 나와서 아무나 와서 봐주세요",
    ],
)
def test_real_visit_is_preserved_even_after_na_or_deureo(text):
    assert requests_visit(text)
    result = run(visit_request(text), FakeProvider(work_category=None))
    assert result.reply.content == VISIT_PURPOSE_QUESTION


@pytest.mark.parametrize(
    "text",
    ["온수가 안 나와서 수리하고 싶어요", "전원이 안 들어와서 수리하고 싶어요"],
)
def test_failure_connective_is_still_not_a_visit(text):
    assert not requests_visit(text)


@pytest.mark.parametrize(
    "text",
    ["에어컨 수리해주세요. 온수가 안나와요.", "온수가 안나와요. 에어컨 수리해주세요."],
)
def test_separate_boiler_symptom_is_preserved_without_the_word_boiler(text):
    req = request(text)
    result = run(
        req, FakeProvider(work_category=None, text_facts=[symptom("온수가 안나와요", text)])
    )
    assert result.facts[0].value == "온수가 안나와요"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.reply.content != UNSUPPORTED_SERVICE_REPLY
    assert result.reply.content.startswith(UNSUPPORTED_SERVICE_REPLY)


@pytest.mark.parametrize("category", [None, "REPAIR"])
@pytest.mark.parametrize(
    "text",
    [
        "보일러 온수가 안나와서 에어컨 수리하고 싶어요",
        "보일러 온수가 안나와요. 에어컨 고장났어요. 수리하고 싶어요",
    ],
)
def test_inline_other_equipment_work_does_not_select_boiler_repair(category, text):
    req = request(text)
    result = run(
        req, FakeProvider(work_category=category, text_facts=[symptom("온수가 안나와요", text)])
    )
    assert result.workCategory.status == "UNCONFIRMED"
    assert result.nextAction.targetFieldKeys == ["work_category"]
    assert result.facts[0].value == "온수가 안나와요"


@pytest.mark.parametrize(
    "text",
    [
        "에어컨 수리하고 싶어요 보일러 온수가 안나와서 수리하고 싶어요",
        "보일러 수리하고 싶어요 에어컨도 수리해주세요",
    ],
)
def test_explicit_boiler_work_is_kept_in_inline_mixed_requests(text):
    req = request(text)
    req.fields = [visit_request("수리요").fields[0]]
    result = run(req, FakeProvider(work_category=None))
    assert result.workCategory.value == "REPAIR"
    assert result.nextAction.action == "CHECK_SCHEDULE"


def test_air_conditioner_heating_alone_remains_outside_boiler_scope():
    text = "에어컨 난방이 안돼요"
    result = run(request(text), FakeProvider(text_facts=[symptom("난방이 안돼요", text)]))
    assert result.reply.content == UNSUPPORTED_SERVICE_REPLY
    assert result.facts == []
    assert result.workCategory.status == "UNCONFIRMED"


def test_unqualified_power_report_after_aircon_keeps_its_equipment_context():
    text = "에어컨 수리해주세요. 전원이 안 들어와요"
    result = run(request(text), FakeProvider(text_facts=[symptom("전원이 안 들어와요", text)]))
    assert result.reply.content == UNSUPPORTED_SERVICE_REPLY
    assert result.facts == []
