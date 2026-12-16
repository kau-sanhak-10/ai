"""서비스의 전체 시간 예산과 비동기 모델 호출 취소를 검증한다."""

import asyncio
import threading
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.intake.bedrock_provider import BedrockExtractionProvider
from app.intake.contracts import (
    CategoryDecision,
    Evidence,
    Message,
    Photo,
    RawObservation,
    Safety,
    Understanding,
)
from app.intake.graph import build_workflow
from app.intake.providers import ExtractedValue, ModelOutput
from app.intake.symptom_rules import reports_possible_gas_leak
from app.main import create_app
from tests.bedrock_fakes import bedrock_response, sdk_client, sdk_session
from tests.test_intake_graph import FakeProvider, payload, run, symptom


class SlowAsyncProvider(FakeProvider):
    def __init__(self):
        super().__init__(text_facts=[symptom()])
        self.started_photos = []
        self.cancelled_photos = []

    async def aextract_message(self, messages):
        await asyncio.sleep(0.15)
        return super().extract_message(messages)

    async def aanalyze_image(self, photo):
        self.started_photos.append(photo.photoId)
        try:
            if photo.photoId == 57:
                await asyncio.Future()
            await asyncio.sleep(0.15)
            return super().analyze_image(photo)
        except asyncio.CancelledError:
            self.cancelled_photos.append(photo.photoId)
            raise

    def extract_message(self, messages):
        raise AssertionError("서비스는 취소 가능한 비동기 경로를 사용해야 합니다")

    def analyze_image(self, photo):
        raise AssertionError("서비스는 취소 가능한 비동기 경로를 사용해야 합니다")


def test_deadline_is_shared_by_text_and_all_photos(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    monkeypatch.setenv("INTAKE_TIMEOUT_SECONDS", "0.6")
    get_settings.cache_clear()
    provider = SlowAsyncProvider()
    body = payload(
        photos=[
            {"photoId": photo_id, "messageId": 900, "imageUrl": "https://example.org/photo.jpg"}
            for photo_id in (56, 57)
        ]
    ).model_dump(mode="json")
    with patch("app.api.inquiries.BedrockExtractionProvider", return_value=provider):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=body,
            headers={"X-Internal-Key": "unit-test"},
        )
    assert response.status_code == 504
    assert response.json()["code"] == "AI_MODEL_TIMEOUT"
    assert response.json()["result"] is None
    assert provider.started_photos == [56, 57]
    assert provider.cancelled_photos == [57]


def test_api_timeout_before_sdk_start_does_not_require_client_cleanup(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    monkeypatch.setenv("INTAKE_TIMEOUT_SECONDS", "0.1")
    get_settings.cache_clear()
    client = sdk_client()

    def slow_build(*args, **kwargs):
        # 그래프 준비 중 전체 예산이 끝나는 CI 상황을 명시적으로 재현한다.
        time.sleep(0.15)
        return build_workflow(*args, **kwargs)

    with (
        patch("boto3.session.Session", return_value=sdk_session(client)),
        patch("app.api.inquiries.build_workflow", side_effect=slow_build),
    ):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=payload().model_dump(mode="json"),
            headers={"X-Internal-Key": "unit-test"},
        )
    assert response.status_code == 504
    assert response.json()["code"] == "AI_MODEL_TIMEOUT"
    assert response.json()["result"] is None
    client.converse.assert_not_called()
    client.close.assert_not_called()


def test_sdk_timeout_stops_waiting_and_closes_client_after_worker_finishes():
    release = threading.Event()
    closed = threading.Event()
    client = sdk_client()

    async def exercise():
        loop = asyncio.get_running_loop()
        converse_started = asyncio.Event()

        def slow_converse(**kwargs):
            loop.call_soon_threadsafe(converse_started.set)
            release.wait(5)
            return bedrock_response(ModelOutput())

        client.converse.side_effect = slow_converse
        provider = BedrockExtractionProvider("unit-test-model")
        task = asyncio.create_task(
            provider._aparse("extract", [{"type": "input_text", "text": "hi"}])
        )
        try:
            # SDK 진입을 확인한 뒤 대기 취소를 검사해 스케줄링 속도에 의존하지 않는다.
            await asyncio.wait_for(converse_started.wait(), timeout=5)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(task, timeout=0.1)
            assert task.cancelled()
            client.converse.assert_called_once()
            assert not closed.is_set()
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    client.close.side_effect = lambda *_: closed.set()
    try:
        with patch("boto3.session.Session", return_value=sdk_session(client)):
            asyncio.run(exercise())
    finally:
        release.set()
        # 정리 실패로 앞선 검증 실패를 가리지 않도록 대기와 검증을 분리한다.
        closed.wait(2)
    assert closed.is_set()
    client.close.assert_called_once()


def test_async_sdk_success_parses_output_and_usage():
    client = sdk_client(ModelOutput())
    provider = BedrockExtractionProvider("unit-test-model")
    session = sdk_session(client)
    with patch("boto3.session.Session", return_value=session) as factory:
        result = asyncio.run(provider._aparse("extract", [{"type": "input_text", "text": "hi"}]))
    assert result.values == []
    assert (provider.input_tokens, provider.output_tokens) == (12, 8)
    factory.assert_called_once_with()
    assert session.client.call_args.kwargs["config"].retries["total_max_attempts"] == 1
    client.close.assert_called_once()


def test_async_service_analyzes_only_new_photo_and_returns_grounded_facts(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    get_settings.cache_clear()
    client = sdk_client(
        ModelOutput(
            values=[
                ExtractedValue(
                    fieldKey="symptom", value="온수가 안 나와요", observedText="온수가 안 나와요"
                )
            ],
            intent="ANSWER",
            workCategory=CategoryDecision(value="REPAIR", status="CONFIRMED"),
        ),
    )
    req = payload(
        photos=[
            {"photoId": photo_id, "messageId": 900, "imageUrl": "https://example.org/photo.jpg"}
            for photo_id in (56, 57)
        ]
    )
    req.messages[0].content = "수리요. 온수가 안 나와요."
    req.processedPhotoIds = [56]
    with (
        patch("boto3.session.Session", return_value=sdk_session(client)),
        patch(
            "app.intake.bedrock_provider.BedrockExtractionProvider.aanalyze_image",
            return_value=Understanding(
                observations=[
                    RawObservation(
                        fieldKey="model",
                        value="A-100",
                        source="PHOTO",
                        evidence=Evidence(photoId=57),
                        observedText="A-100",
                    )
                ]
            ),
        ) as analyze_photo,
    ):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "unit-test"},
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["analyzedPhotoIds"] == [57]
    assert result["nextAction"]["action"] == "CHECK_SCHEDULE"
    photo_fact = next(f for f in result["facts"] if f["fieldKey"] == "model")
    assert photo_fact["value"] == "A-100"
    assert photo_fact["evidence"]["photoId"] == 57
    assert analyze_photo.await_args.args[0].photoId == 57
    assert client.converse.call_count == 1
    assert client.close.call_count == 1


@pytest.mark.parametrize("same_turn", [True, False])
def test_transient_failure_does_not_consume_photo_or_drop_success(monkeypatch, same_turn):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    calls = []

    def analyze(photo, remaining):
        calls.append((photo.photoId, remaining()))
        if photo.photoId == 56:
            raise TimeoutError
        return Understanding(
            observations=[
                RawObservation(
                    fieldKey="error_code",
                    value="E495",
                    source="PHOTO",
                    evidence=Evidence(photoId=57),
                )
            ]
        )

    req = payload(
        photos=[
            {"photoId": 56, "messageId": 900, "imageUrl": "https://example.org/a"},
            {
                "photoId": 57,
                "messageId": 900 if same_turn else 901,
                "imageUrl": "https://example.org/b",
            },
        ]
    )
    req.messages[0].content = ""
    if not same_turn:
        req.messages.append(req.messages[0].model_copy(update={"messageId": 901}))
    provider = BedrockExtractionProvider("local", photo_analyzer=analyze)
    with patch("app.api.inquiries.BedrockExtractionProvider", return_value=provider):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "unit-test"},
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert [p for p, _ in calls] == ([56, 57] if same_turn else [57, 56])
    assert all(0 < remaining <= 24 for _, remaining in calls)
    assert result["analyzedPhotoIds"] == [57]
    assert result["photoGuidance"] == [
        {"photoId": 56, "reason": "ANALYSIS_FAILED", "target": "UNKNOWN"}
    ]
    fact = next(f for f in result["facts"] if f["fieldKey"] == "error_code")
    assert fact["value"] == "E495" and fact["evidence"]["photoId"] == 57


def test_overlapping_downloads_do_not_decode_cancelled_photos(monkeypatch):
    from functools import partial

    from app.intake import photo_vision

    started, fetched, release = threading.Event(), threading.Event(), threading.Event()
    decoded = []
    settings = Settings(
        _env_file=None, photo_s3_bucket="unit-test", photo_yolo_model="y", photo_ocr_models_dir="o"
    )

    def download(url, *_):
        if url.endswith("/2"):
            fetched.set()
        return url[-1].encode()

    def decode(data):
        decoded.append(data)
        if data == b"1":
            started.set()
            assert release.wait(5)
        return None

    monkeypatch.setattr(photo_vision, "fetch_photo", download)
    monkeypatch.setattr(photo_vision, "decode_photo", decode)
    read = partial(photo_vision.analyze_photo, settings=settings)

    async def check():
        def submit(i):
            provider = BedrockExtractionProvider("local", photo_analyzer=read)
            photo = Photo(photoId=i, messageId=1, imageUrl=f"https://example.org/{i}")
            return asyncio.create_task(provider.aanalyze_image(photo))

        first = submit(1)
        try:
            assert await asyncio.to_thread(started.wait, 2)
            second = submit(2)
            assert await asyncio.to_thread(fetched.wait, 2)
            second.cancel()
            first.cancel()
            await asyncio.gather(first, second, return_exceptions=True)
        finally:
            release.set()
        result = await submit(3)
        assert result.photoGuidance.photoId == 3
        assert result.photoGuidance.reason == "FILE_UNREADABLE"

    asyncio.run(check())
    assert decoded == [b"1", b"3"]


def test_reply_reserve_does_not_start_another_photo():
    calls = []
    provider = BedrockExtractionProvider("local", photo_analyzer=lambda p, _: calls.append(p))
    provider._deadline = time.monotonic() + 0.5
    photo = Photo(photoId=1, messageId=1, imageUrl="https://example.org/a")
    result = asyncio.run(provider.aanalyze_image(photo))
    assert result.photoGuidance.reason == "ANALYSIS_FAILED"
    assert calls == []


def test_text_and_new_photo_start_before_either_finishes(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    monkeypatch.setenv("INTAKE_TIMEOUT_SECONDS", "1")
    get_settings.cache_clear()

    class ConcurrentProvider(FakeProvider):
        text_started = asyncio.Event()
        photo_started = asyncio.Event()

        async def aextract_message(self, messages):
            self.text_started.set()
            await self.photo_started.wait()
            return Understanding(observations=[symptom()])

        async def aanalyze_image(self, photo):
            self.photo_started.set()
            await self.text_started.wait()
            return Understanding()

    req = payload(photos=[{"photoId": 56, "messageId": 900, "imageUrl": "https://example.org/x"}])
    with patch("app.api.inquiries.BedrockExtractionProvider", return_value=ConcurrentProvider()):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "unit-test"},
        )
    assert response.status_code == 200
    assert response.json()["result"]["analyzedPhotoIds"] == [56]


@pytest.mark.parametrize(
    "case",
    [
        "direct_request",
        "known_safety",
        "detected_safety",
        "gas_report",
        "gas_report_followed_by_photo",
        "gas_report_intense",
        "gas_report_dizziness",
        "gas_report_ongoing",
        "gas_report_with_location",
        "gas_report_with_other_symptom",
        "gas_report_after_heating",
        "gas_report_after_quoted_code",
        "gas_report_before_question",
        "gas_report_with_other_denial",
        "gas_report_before_unrelated_current_denial",
        "gas_report_with_unrelated_current_denial",
    ],
)
def test_urgent_handoff_never_waits_for_photo(monkeypatch, case):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    monkeypatch.setenv("INTAKE_TIMEOUT_SECONDS", "1")
    get_settings.cache_clear()

    class UrgentProvider(FakeProvider):
        photo_started = asyncio.Event()
        photo_cancelled = False

        async def aextract_message(self, messages):
            assert case == "detected_safety"
            await self.photo_started.wait()
            return Understanding(safety=Safety(flag=True, reasons=["SAFETY"]))

        async def aanalyze_image(self, photo):
            self.photo_started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                self.photo_cancelled = True
                raise

    provider = UrgentProvider()
    req = payload(photos=[{"photoId": 56, "messageId": 900, "imageUrl": "https://example.org/x"}])
    if case == "direct_request":
        req.messages[0].content = "사장님과 통화하고 싶어요."
    if case.startswith("gas_report"):
        req.messages[0].content = {
            "gas_report_intense": "가스 냄새가 심하게 나요",
            "gas_report_dizziness": "가스냄새가 나는데 어지러워요",
            "gas_report_ongoing": "가스 냄새가 너무 많이 나고 있어요",
            "gas_report_with_location": "지금 집에서 가스 냄새가 나요",
            "gas_report_with_other_symptom": "온수도 안 나오고 가스 냄새가 나요.",
            "gas_report_after_heating": "방이 안따뜻해요. 가스 냄새도 나요.",
            "gas_report_after_quoted_code": "보일러에 'E1'이 뜨고 가스 냄새가 나서 어지러워요.",
            "gas_report_before_question": "가스 냄새가 나요, 어떻게 하죠?",
            "gas_report_with_other_denial": "가스 냄새가 나는데 소리는 지금은 안 나요.",
            "gas_report_before_unrelated_current_denial": (
                "가스 냄새가 나요, 경보음이 났는데 지금은 안 나요."
            ),
            "gas_report_with_unrelated_current_denial": (
                "가스 냄새가 나는데 경보음이 났고 지금은 안 나요."
            ),
        }.get(case, "보일러 있는 곳에서 가스 냄새가 나요. 어떻게 하죠?")
    if case == "gas_report_followed_by_photo":
        req.messages.append(
            Message(
                messageId=901, sender="CUSTOMER", content="", createdAt=req.messages[0].createdAt
            )
        )
        req.photos[0].messageId = 901
    req.safetyFlag = case == "known_safety"
    with patch("app.api.inquiries.BedrockExtractionProvider", return_value=provider):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "unit-test"},
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["nextAction"]["action"] == "ESCALATE_TO_OWNER"
    assert result["safety"]["flag"] == (case != "direct_request")
    assert result["analyzedPhotoIds"] == []
    if case.startswith("gas_report"):
        assert result["nextAction"]["ruleReason"] == "SAFETY"
        assert result["safety"]["reasons"] == ["POSSIBLE_GAS_LEAK"]
        assert "안전한 곳에서 119" in result["reply"]["content"]
    assert (
        provider.photo_started.is_set() == provider.photo_cancelled == (case == "detected_safety")
    )


@pytest.mark.parametrize(
    "text",
    [
        "가스 냄새가 나요?",
        "가스 냄새는 안 나요.",
        "방이 안따뜻해요. 가스 냄새도 안 나요.",
        "가스 냄새가 나면 어떻게 해요?",
        "어제는 가스 냄새가 났어요.",
        "가스보일러 난방이 안 돼요.",
        "가스 냄새가 심하게 나면 어떻게 하나요?",
        "가스 냄새가 심하게 났는데 지금은 안 나요.",
        '"가스 냄새가 심하게 나요"라는 예문이에요.',
        "온수도 안 나오고 가스 냄새가 나요?",
        "온수도 안 나오고 가스 냄새는 안 나요.",
        "온수도 안 나오고 가스 냄새가 나면 어떻게 해요?",
        "“온수도 안 나오고 가스 냄새가 나요.”라는 예문이에요.",
        "온수도 안 나오고 가스 냄새가 나서 확인했는데 지금은 안 나요.",
        "온수도 안 나오고 가스 냄새가 나서 확인했는데, 지금은 안 나요.",
        "가스 냄새가 나요, 경보음이 났는데 지금은 가스 냄새가 안 나요.",
    ],
)
def test_non_reports_do_not_force_gas_handoff(text):
    assert not reports_possible_gas_leak(text)


def test_already_answered_gas_report_does_not_override_new_turn():
    messages = [
        ("CUSTOMER", "가스 냄새가 나요."),
        ("OWNER", "안전 확인을 마쳤어요."),
        ("CUSTOMER", "온수가 안 나와요."),
    ]
    request = payload(
        messages=[
            {
                "messageId": index,
                "sender": sender,
                "content": text,
                "createdAt": "2026-11-10T00:00:00+09:00",
            }
            for index, (sender, text) in enumerate(messages, 1)
        ]
    )
    result = run(request, FakeProvider())
    assert not result.safety.flag
    assert result.nextAction.ruleReason != "SAFETY"


@pytest.mark.parametrize("seconds", [0, -1, 30, 31])
def test_deadline_must_be_positive_and_less_than_spring_timeout(seconds):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, intake_timeout_seconds=seconds)


@pytest.mark.parametrize(
    "failure, status, code",
    [
        ("timeout", 504, "AI_MODEL_TIMEOUT"),
        ("api", 502, "AI_MODEL_ERROR"),
        ("invalid", 502, "AI_OUTPUT_INVALID"),
    ],
)
def test_partial_photo_success_is_never_published_as_a_success(monkeypatch, failure, status, code):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    monkeypatch.setenv("INTAKE_TIMEOUT_SECONDS", "0.6" if failure == "timeout" else "2")
    get_settings.cache_clear()

    class PartialPhotoProvider(FakeProvider):
        def __init__(self):
            super().__init__(text_facts=[symptom()])
            self.started = []
            self.finished = []
            self.active = set()
            self.cancelled = []

        async def aextract_message(self, messages):
            return super().extract_message(messages)

        async def aanalyze_image(self, photo):
            self.started.append(photo.photoId)
            self.active.add(photo.photoId)
            try:
                if photo.photoId == 56:
                    self.finished.append(56)
                    return Understanding()
                if failure == "timeout":
                    await asyncio.Future()
                if failure == "api":
                    raise RuntimeError("simulated provider failure")
                raise ValueError("simulated invalid output")
            except asyncio.CancelledError:
                self.cancelled.append(photo.photoId)
                raise
            finally:
                self.active.remove(photo.photoId)

    provider = PartialPhotoProvider()
    req = payload(
        photos=[
            {"photoId": photo_id, "messageId": 900, "imageUrl": "https://example.org/photo.jpg"}
            for photo_id in (56, 57, 58)
        ]
    )
    with patch("app.api.inquiries.BedrockExtractionProvider", return_value=provider):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "unit-test"},
        )
    assert response.status_code == status
    assert response.json()["code"] == code
    assert response.json()["result"] is None
    assert provider.started == [56, 57]
    assert provider.finished == [56]
    assert provider.active == set()
    assert provider.cancelled == ([57] if failure == "timeout" else [])
    assert req.processedPhotoIds == []


def test_photo_format_failure_does_not_retry_or_mark_complete(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "unit-test")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "unit-test-model")
    get_settings.cache_clear()
    text = ModelOutput(
        values=[
            ExtractedValue(
                fieldKey="symptom",
                value="온수가 안 나와요",
                observedText="온수가 안 나와요",
            )
        ],
        workCategory=CategoryDecision(value="REPAIR", status="CONFIRMED"),
    )
    client = sdk_client(text)
    req = payload(
        photos=[
            {
                "photoId": 56,
                "messageId": 900,
                "imageUrl": "https://example.org/photo.jpg",
            }
        ]
    )
    req.messages[0].content = "온수가 안 나와요."
    with (
        patch("boto3.session.Session", return_value=sdk_session(client)),
        patch(
            "app.intake.bedrock_provider.BedrockExtractionProvider.aanalyze_image",
            side_effect=ValueError("invalid photo pipeline output"),
        ) as analyze_photo,
    ):
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=req.model_dump(mode="json"),
            headers={"X-Internal-Key": "unit-test"},
        )
    analyze_photo.assert_awaited_once()
    assert response.status_code == 502
    assert response.json()["code"] == "AI_OUTPUT_INVALID"
    assert response.json()["result"] is None
