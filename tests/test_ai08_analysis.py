"""AI-08 / O-10: 합의된 성공·실패 메타데이터와 실제 실패 단계 검증."""

import asyncio
import json
from unittest.mock import patch

import httpx
import pytest
from botocore.exceptions import ClientError, NoCredentialsError
from fastapi.testclient import TestClient

from app.api import inquiries
from app.core.config import get_settings
from app.intake.context import PROMPT_VERSION
from app.intake.contracts import CategoryDecision, ManualHit
from app.intake.diagnostics import AnalysisProgress
from app.intake.graph import build_workflow
from app.intake.providers import ModelOutput
from app.intake.rules import IntakeRules, load_rules
from app.main import create_app
from tests.bedrock_fakes import sdk_client, sdk_session
from tests.test_intake_graph import FakeProvider, payload, symptom

PATH = "/internal/v1/inquiries/analyze"
HEADERS = {"X-Internal-Key": "test-key"}
BUNDLE = "manual-test-commit"


@pytest.fixture
def analysis_client(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "test-key")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "test-model")
    monkeypatch.setenv("MANUAL_VERSION", BUNDLE)
    return TestClient(create_app())


def failure_body(response, *, stage, model=None, rule=True):
    body = response.json()
    assert body["success"] is False
    assert body["result"] is None
    assert body["failure"] == {
        "failedStage": stage,
        "promptVersion": PROMPT_VERSION,
        "ruleVersion": load_rules().version if rule else None,
        "manualVersion": BUNDLE,
        "modelName": model,
    }
    return body


def test_success_reports_unused_manual_without_changing_stage_contract(analysis_client, caplog):
    client = sdk_client(ModelOutput())
    with patch("boto3.session.Session", return_value=sdk_session(client)):
        response = analysis_client.post(
            PATH, json=payload().model_dump(mode="json"), headers=HEADERS
        )
    assert response.status_code == 200
    body = response.json()
    assert "failure" not in body
    assert "stage" not in body["result"]
    assert body["result"]["manualVersion"] is None
    assert body["result"]["ruleVersion"] == load_rules().version
    event = next(json.loads(r.message) for r in caplog.records if r.name == "app.intake.audit")
    assert event["manualVersion"] is None


def test_success_audit_records_the_used_manual_bundle(analysis_client, monkeypatch, caplog):
    req = payload(
        fields=[
            {"fieldKey": key, "value": value, "source": "CUSTOMER", "status": "CONFIRMED"}
            for key, value in [
                ("manufacturer", "test-maker"),
                ("model", "test-model"),
                ("symptom", "난방이 안 돼요"),
            ]
        ]
    )
    req.messages[0].content += " 설명서의 안내가 무슨 뜻인가요?"
    hit = ManualHit(
        documentId="test-document",
        manufacturer="test-maker",
        model="test-model",
        page=3,
        text="검증용 매뉴얼 근거",
    )

    def workflow(provider, rules, **kwargs):
        return build_workflow(provider, rules, manual_search=lambda *_: [hit], **kwargs)

    monkeypatch.setattr(inquiries, "build_workflow", workflow)
    client = sdk_client(
        ModelOutput(
            intent="ANSWER", workCategory=CategoryDecision(value="REPAIR", status="CONFIRMED")
        )
    )
    with patch("boto3.session.Session", return_value=sdk_session(client)):
        response = analysis_client.post(PATH, json=req.model_dump(mode="json"), headers=HEADERS)
    assert response.status_code == 200
    event = next(json.loads(r.message) for r in caplog.records if r.name == "app.intake.audit")
    assert event["manualVersion"] == response.json()["result"]["manualVersion"] == BUNDLE


@pytest.mark.parametrize(
    "error,called",
    [(ValueError("private-output"), True), (NoCredentialsError(), False)],
)
def test_extract_failure_only_names_an_actually_called_model(
    analysis_client, caplog, error, called
):
    client = sdk_client()
    if called:
        client.converse.side_effect = error
        session = sdk_session(client)
    else:
        session = sdk_session(client)
        session.client.side_effect = error
    with patch("boto3.session.Session", return_value=session):
        response = analysis_client.post(
            PATH, json=payload().model_dump(mode="json"), headers=HEADERS
        )
    assert response.status_code == 502
    failure_body(response, stage="EXTRACT", model="test-model" if called else None)
    assert "private-output" not in response.text + caplog.text
    assert client.converse.call_count == int(called)
    event = next(json.loads(r.message) for r in caplog.records if r.name == "app.intake.audit")
    assert event["manualVersion"] == response.json()["failure"]["manualVersion"] == BUNDLE


def test_aws_error_preserves_existing_code_and_failure_metadata(analysis_client):
    client = sdk_client()
    client.converse.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "private-aws"}}, "Converse"
    )
    with patch("boto3.session.Session", return_value=sdk_session(client)):
        response = analysis_client.post(
            PATH, json=payload().model_dump(mode="json"), headers=HEADERS
        )
    assert failure_body(response, stage="EXTRACT", model="test-model")["code"] == "AI_MODEL_ERROR"
    assert "private-aws" not in response.text


def test_missing_model_is_before_graph_and_never_claims_a_call(analysis_client, monkeypatch):
    monkeypatch.delenv("BEDROCK_MODEL_ID")
    get_settings.cache_clear()
    with patch("boto3.session.Session") as session:
        response = analysis_client.post(
            PATH, json=payload().model_dump(mode="json"), headers=HEADERS
        )
    assert failure_body(response, stage=None)["code"] == "AI_MODEL_ERROR"
    session.assert_not_called()


def test_unreadable_rules_do_not_substitute_deployment_commit(analysis_client, monkeypatch):
    monkeypatch.setenv("RULES_COMMIT_SHA", "a" * 40)
    get_settings.cache_clear()
    with patch("app.api.inquiries.load_rules", side_effect=RuntimeError("AI_RULES_UNAVAILABLE")):
        response = analysis_client.post(
            PATH, json=payload().model_dump(mode="json"), headers=HEADERS
        )
    assert response.status_code == 503
    assert failure_body(response, stage=None, rule=False)["code"] == "AI_RULES_UNAVAILABLE"


@pytest.mark.parametrize("phase", ["DECIDE", "SUMMARY"])
def test_reports_the_failing_node_instead_of_previous_completed_stage(
    analysis_client, monkeypatch, phase
):
    def fail(*args, **kwargs):
        raise ValueError("private-node-failure")

    if phase == "DECIDE":
        monkeypatch.setattr(IntakeRules, "required_fields", fail)
    else:
        monkeypatch.setattr("app.intake.graph.Reply", fail)
    client = sdk_client(ModelOutput())
    with patch("boto3.session.Session", return_value=sdk_session(client)):
        response = analysis_client.post(
            PATH, json=payload().model_dump(mode="json"), headers=HEADERS
        )
    assert response.status_code == 502
    assert failure_body(response, stage=phase, model="test-model")["code"] == "AI_OUTPUT_INVALID"
    assert "private-node-failure" not in response.text


def test_timeout_keeps_the_active_stage_and_called_model(analysis_client, monkeypatch):
    async def wait(self, *_):
        self.model_calls += 1
        await asyncio.Future()

    monkeypatch.setenv("INTAKE_TIMEOUT_SECONDS", "0.1")
    get_settings.cache_clear()
    monkeypatch.setattr("app.intake.bedrock_provider.BedrockExtractionProvider._aparse", wait)
    response = analysis_client.post(PATH, json=payload().model_dump(mode="json"), headers=HEADERS)
    assert response.status_code == 504
    assert failure_body(response, stage="EXTRACT", model="test-model")["code"] == "AI_MODEL_TIMEOUT"


def test_validation_before_graph_keeps_existing_field_errors(analysis_client):
    body = payload().model_dump(mode="json")
    body["inputVersion"] = -1
    with patch("boto3.session.Session") as session:
        response = analysis_client.post(PATH, json=body, headers=HEADERS)
    assert response.status_code == 400
    data = response.json()
    assert data["result"][0]["field"] == "inputVersion"
    assert data["failure"]["failedStage"] is None
    assert data["failure"]["ruleVersion"] is None
    assert data["failure"]["modelName"] is None
    session.assert_not_called()


def test_broken_json_has_failure_without_changing_null_result(analysis_client):
    response = analysis_client.post(
        PATH, content="{broken", headers={**HEADERS, "Content-Type": "application/json"}
    )
    assert response.status_code == 400
    failure_body(response, stage=None, rule=False)


@pytest.mark.parametrize("async_mode", [False, True])
@pytest.mark.parametrize("has_hits", [False, True])
@pytest.mark.parametrize("bundle_version", [None, BUNDLE])
def test_manual_version_is_only_attached_when_the_bundle_is_used(
    async_mode, has_hits, bundle_version
):
    class SideQuestionProvider(FakeProvider):
        async def aextract_message(self, messages):
            return self.extract_message(messages)

    req = payload(
        fields=[
            {"fieldKey": key, "value": value, "source": "CUSTOMER", "status": "CONFIRMED"}
            for key, value in [("manufacturer", "test-maker"), ("model", "test-model")]
        ]
    )
    req.messages[0].content += " 설명서의 안내가 무슨 뜻인가요?"
    hit = ManualHit(
        documentId="test-document",
        manufacturer="test-maker",
        model="test-model",
        page=3,
        text="검증용 매뉴얼 근거",
    )
    stages = []
    graph = build_workflow(
        SideQuestionProvider(text_facts=[symptom()]),
        load_rules(),
        asynchronous=async_mode,
        manual_search=lambda *_: [hit] if has_hits else [],
        manual_version=bundle_version,
        on_stage=stages.append,
    )
    state = {"request": req, "observations": []}
    if has_hits and bundle_version is None:
        with pytest.raises(ValueError, match="매뉴얼 묶음 버전"):
            asyncio.run(graph.ainvoke(state)) if async_mode else graph.invoke(state)
        return
    result = (asyncio.run(graph.ainvoke(state)) if async_mode else graph.invoke(state))["result"]
    assert result.manualVersion == (bundle_version if has_hits else None)
    if has_hits:
        assert result.interpretations[0].reference == {"documentId": "test-document", "page": "3"}
    assert stages[0] == "EXTRACT" and stages[-1] == "SUMMARY"


def test_concurrent_requests_do_not_share_progress(analysis_client, monkeypatch):
    class FailingGraph:
        def __init__(self, provider, on_stage):
            self.provider, self.on_stage = provider, on_stage

        async def ainvoke(self, state):
            first = state["request"].requestId == "extract-failure"
            self.on_stage("EXTRACT" if first else "DECIDE")
            self.provider.model_calls = int(first)
            await asyncio.sleep(0.03 if first else 0.01)
            raise ValueError("test failure")

    def workflow(provider, rules, *, on_stage, **kwargs):
        return FailingGraph(provider, on_stage)

    monkeypatch.setattr(inquiries, "build_workflow", workflow)

    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
        ) as client:
            return await asyncio.gather(
                *[
                    client.post(
                        PATH,
                        headers=HEADERS,
                        json=payload()
                        .model_copy(update={"requestId": request_id})
                        .model_dump(mode="json"),
                    )
                    for request_id in ["extract-failure", "decide-failure"]
                ]
            )

    first, second = asyncio.run(send())
    failure_body(first, stage="EXTRACT", model="test-model")
    failure_body(second, stage="DECIDE")


def test_unknown_progress_has_null_stage_and_model():
    assert AnalysisProgress().failure().failedStage is None
    assert AnalysisProgress().failure().modelName is None
