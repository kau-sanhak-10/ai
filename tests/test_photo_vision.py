import sys
from io import BytesIO
from threading import Event
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageOps

from app.common.errors import BusinessException, ErrorCode
from app.intake import photo_vision
from app.intake.contracts import CategoryDecision, Message
from app.intake.photo_vision import (
    decode_photo,
    extract_pixels,
    unreadable_target,
    validate_s3_photo_url,
)
from app.intake.providers import ExtractedValue, ModelOutput
from app.intake.vision_rules import extract
from app.intake.vision_text import extract_with_text
from app.main import create_app
from tests.bedrock_fakes import sdk_client, sdk_session
from tests.test_intake_graph import payload

BUCKET = "ilro-test-photos"
REGION = "ap-northeast-2"
QUERY = "X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=" + "a" * 64
URL = f"https://{BUCKET}.s3.{REGION}.amazonaws.com/inquiries/8/photo.png?{QUERY}"


def test_only_signed_url_for_own_bucket():
    validate_s3_photo_url(URL, BUCKET, REGION)
    validate_s3_photo_url(
        f"https://s3.{REGION}.amazonaws.com/{BUCKET}/photo.png?{QUERY}", BUCKET, REGION
    )
    for forbidden in (
        URL.replace(BUCKET, "different"),
        URL.replace("amazonaws.com/", "amazonaws.com.example.org/"),
        URL.replace("amazonaws.com/", "amazonaws.com:444/"),
        URL.replace("https://", "https://user@"),
        URL.split("?")[0],
        f"https://s3.{REGION}.amazonaws.com/{BUCKET}-other/photo.png?{QUERY}",
    ):
        with pytest.raises(ValueError):
            validate_s3_photo_url(forbidden, BUCKET, REGION)


def test_only_s3_ok_response_is_read_and_no_redirect(monkeypatch):
    from app.common.errors import BusinessException
    from app.intake.photo_vision import fetch_photo

    connection = MagicMock()
    response = connection.getresponse.return_value.__enter__.return_value
    response.status = 302
    transport = Mock(return_value=connection)
    monkeypatch.setattr("app.intake.photo_vision.HTTPSConnection", transport)
    with pytest.raises(BusinessException):
        fetch_photo(URL, BUCKET, REGION, lambda: 5)
    transport.assert_called_once_with(f"{BUCKET}.s3.{REGION}.amazonaws.com", timeout=5.0)
    response.read1.assert_not_called()
    connection.close.assert_called_once()


def test_large_phone_photo_is_reduced_before_exif_copy(monkeypatch):
    source = BytesIO()
    exif = Image.Exif()
    exif[274] = 6  # 90° clockwise
    Image.new("RGB", (4096, 1024), "white").save(source, format="JPEG", exif=exif)
    transpose = ImageOps.exif_transpose

    def checked(image):
        assert max(image.size) <= 2048
        return transpose(image)

    monkeypatch.setattr(ImageOps, "exif_transpose", checked)
    result = decode_photo(source.getvalue())
    assert result.size == (512, 2048)
    assert result.getpixel((0, 0)) == (255, 255, 255)


def test_48mp_iphone_photo_is_read_at_reduced_size_with_rotation():
    """12/16: 아이폰 4800만 화소(8064x6048) 사진이 화소 한도에 걸려 분석 전체가 실패했다."""
    source = BytesIO()
    exif = Image.Exif()
    exif[274] = 6  # 90° clockwise
    Image.new("RGB", (8064, 6048), "white").save(source, format="JPEG", exif=exif)
    result = decode_photo(source.getvalue())
    assert result.size == (1536, 2048)
    assert result.getpixel((0, 0)) == (255, 255, 255)


def test_jpeg_still_rejected_when_reduced_size_is_over_limit(monkeypatch):
    source = BytesIO()
    Image.new("RGB", (8064, 6048), "white").save(source, format="JPEG")
    # 2048에 맞춰 줄여 읽으면 4032x3024 - 그래도 한도를 넘으면 거절한다.
    monkeypatch.setattr("app.intake.photo_vision.MAX_PIXELS", 4032 * 3024 - 1)
    from app.common.errors import BusinessException

    with pytest.raises(BusinessException):
        decode_photo(source.getvalue())


def test_phone_jpeg_with_auxiliary_frame_reads_only_primary():
    source = BytesIO()
    Image.new("RGB", (24, 16), "white").save(
        source, format="MPO", save_all=True, append_images=[Image.new("RGB", (8, 8), "black")]
    )
    result = decode_photo(source.getvalue())
    assert result.size == (24, 16)
    assert result.getpixel((0, 0)) == (255, 255, 255)


def test_pillow_transparency_and_pixel_limits(monkeypatch):
    source = BytesIO()
    Image.new("RGBA", (2, 2), (10, 20, 30, 0)).save(source, format="PNG")
    assert decode_photo(source.getvalue()).getpixel((0, 0)) == (255, 255, 255)
    monkeypatch.setattr("app.intake.photo_vision.MAX_PIXELS", 3)
    from app.common.errors import BusinessException

    with pytest.raises(BusinessException):
        decode_photo(source.getvalue())


@pytest.mark.parametrize(("screen_text", "expected"), [("A6", "A6"), ("28", None), ("28℃", None)])
def test_only_explicit_display_error_is_reported(screen_text, expected):
    result, _ = extract(
        {
            "object_type": "BOILER_CONTROLLER",
            "photo_type": "CONTROLLER",
            "regions": [
                {
                    "id": "display",
                    "kind": "display",
                    "bbox": [0, 0, 1, 1],
                    "texts": [
                        {
                            "text": screen_text,
                            "score": 0.99,
                            "complete": True,
                            "bbox": [0.1, 0.1, 0.3, 0.3],
                        }
                    ],
                }
            ],
        }
    )
    assert result["error_code"] == expected


def test_guidance_distinguishes_target_size_and_blur_without_flagging_readable_display():
    image = Image.linear_gradient("L").resize((640, 640))
    body = {"photo_type": "BODY"}
    assert unreadable_target(image, body, [], []) == {
        "target": "LABEL",
        "reason": "TARGET_NOT_VISIBLE",
    }
    assert (
        unreadable_target(
            image,
            body,
            [
                {"class": "boiler_nameplate", "bbox": [0.4, 0.4, 0.5, 0.5], "score": 0.9},
            ],
            [],
        )["reason"]
        == "SMALL_TEXT"
    )
    assert unreadable_target(image, {"photo_type": "NAMEPLATE"}, [], [])["reason"] == "BLUR_LIKELY"
    assert (
        unreadable_target(image, {"photo_type": "CONTROLLER", "display_text": "28℃"}, [], [])
        is None
    )


def test_controller_label_row_does_not_overwrite_boiler_or_display():
    texts = [
        ("실내온도조절기", [0.1, 0.1, 0.5, 0.2]),
        ("모델명", [0.1, 0.6, 0.28, 0.7]),
        ("CTRL-1", [0.32, 0.6, 0.50, 0.7]),
        ("A6", [0.5, 0.35, 0.63, 0.44]),
    ]
    tokens = [dict(text=text, bbox=bbox, score=0.99, complete=True) for text, bbox in texts]
    result = extract_with_text([{"class": "display", "bbox": [0.4, 0.3, 0.7, 0.5]}], tokens)
    assert (result["controller_model"], result["model"], result["error_code"]) == (
        "CTRL-1",
        None,
        "A6",
    )


def test_corrupt_photo_preserves_text_and_does_not_force_handoff(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "internal-test-key")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "text-model")
    monkeypatch.setenv("PHOTO_S3_BUCKET", BUCKET)
    monkeypatch.setenv("PHOTO_YOLO_MODEL", "test.pt")
    monkeypatch.setenv("PHOTO_OCR_MODELS_DIR", "models")
    fetch = Mock(return_value=b"\x89PNG\r\n\x1a\n" + b"broken")
    monkeypatch.setattr("app.intake.photo_vision.fetch_photo", fetch)
    text = ModelOutput(
        values=[
            ExtractedValue(
                fieldKey="symptom", value="온수가 안 나와요", observedText="온수가 안 나와요"
            )
        ],
        workCategory=CategoryDecision(value="REPAIR", status="CONFIRMED"),
    )
    monkeypatch.setattr("boto3.session.Session", lambda: sdk_session(sdk_client(text)))
    infer = Mock(side_effect=AssertionError("invalid image bytes must not reach the models"))
    monkeypatch.setattr("app.intake.photo_vision._engines", infer)
    request = payload(photos=[{"photoId": 27, "messageId": 900, "imageUrl": URL}])
    request.messages[0].content = "수리요. 온수가 안 나와요."
    headers = {"X-Internal-Key": "internal-test-key"}
    path = "/internal/v1/inquiries/analyze"
    client = TestClient(create_app())
    first = client.post(path, json=request.model_dump(mode="json"), headers=headers)
    assert first.status_code == 200
    result = first.json()["result"]
    assert result["nextAction"]["action"] == "CHECK_SCHEDULE"
    assert [(f["fieldKey"], f["source"]) for f in result["facts"]] == [("symptom", "CUSTOMER")]
    assert result["photoGuidance"] == [
        {"photoId": 27, "target": "UNKNOWN", "reason": "FILE_UNREADABLE"}
    ]
    assert "첨부한 사진 파일을 읽지 못했어요" in result["reply"]["content"]
    assert "다시 보낼" not in result["reply"]["content"]
    assert result["analyzedPhotoIds"] == [27]
    request.processedPhotoIds = [27]
    retry = client.post(path, json=request.model_dump(mode="json"), headers=headers)
    assert retry.status_code == 200 and retry.json()["result"]["photoGuidance"] == []
    fetch.assert_called_once()
    infer.assert_not_called()


def test_photo_timeout_does_not_wait_for_running_ocr(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "internal-test-key")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "text-model")
    monkeypatch.setenv("PHOTO_S3_BUCKET", BUCKET)
    monkeypatch.setenv("PHOTO_YOLO_MODEL", "test.pt")
    monkeypatch.setenv("PHOTO_OCR_MODELS_DIR", "models")
    monkeypatch.setenv("INTAKE_TIMEOUT_SECONDS", "1")
    started, release, finished = Event(), Event(), Event()

    def blocked_ocr(*args, **kwargs):
        started.set()
        release.wait(5)
        finished.set()

    monkeypatch.setattr("app.api.inquiries.analyze_photo", blocked_ocr)
    request = payload(photos=[{"photoId": 27, "messageId": 900, "imageUrl": URL}])
    request.messages[0].content = ""
    try:
        response = TestClient(create_app()).post(
            "/internal/v1/inquiries/analyze",
            json=request.model_dump(mode="json"),
            headers={"X-Internal-Key": "internal-test-key"},
        )
        assert started.is_set() and not finished.is_set()
        assert response.status_code == 200
        result = response.json()["result"]
        assert result["photoGuidance"][0]["reason"] == "ANALYSIS_FAILED"
        assert result["nextAction"]["targetFieldKeys"] == ["symptom"]
        assert "사진을 분석하지 못했어요" in result["reply"]["content"]
        assert not result["facts"]
    finally:
        release.set()
        if started.is_set():
            assert finished.wait(2)


def test_worker_applies_thread_limit_before_yolo(monkeypatch):
    torch = Mock()
    torch.get_num_threads.return_value = 8
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "numpy", Mock())
    detector = Mock()

    def predict(**kwargs):
        torch.set_num_threads.assert_called_once_with(1)
        raise RuntimeError("end of thread-limit probe")

    detector.predict.side_effect = predict
    with pytest.raises(RuntimeError, match="end of thread-limit probe"):
        extract_pixels(Image.new("RGB", (24, 24)), detector, None, lambda: None, 1)


def test_service_keeps_controller_model_separate_from_boiler_model(monkeypatch):
    monkeypatch.setenv("INTERNAL_KEY", "internal-test-key")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "text-model")
    monkeypatch.setenv("PHOTO_S3_BUCKET", BUCKET)
    monkeypatch.setenv("PHOTO_YOLO_MODEL", "test.pt")
    monkeypatch.setenv("PHOTO_OCR_MODELS_DIR", "models")
    photo = {"photoId": 27, "messageId": 1, "imageUrl": URL}
    data = BytesIO()
    Image.new("RGB", (24, 24)).save(data, format="PNG")
    fetch = Mock(return_value=data.getvalue())
    aws = Mock(side_effect=AssertionError("a photo-only request must not contact Bedrock"))
    monkeypatch.setattr("app.intake.photo_vision.fetch_photo", fetch)
    monkeypatch.setattr("app.intake.bedrock_provider.boto3.session.Session", aws)
    monkeypatch.setattr("app.intake.photo_vision._engines", lambda *_: (None, None))
    monkeypatch.setattr(
        "app.intake.photo_vision.extract_pixels",
        lambda *_: {
            "photo_type": "CONTROLLER",
            "manufacturer": "RINNAI",
            "model": "WRONG-1",
            "controller_model": "CTRL-1",
            "error_code": None,
            "guidance": {"target": "DISPLAY", "reason": "SMALL_TEXT"},
        },
    )
    request = payload(photos=[photo])
    request.messages = [
        Message(messageId=1, sender="CUSTOMER", content="", createdAt="2026-11-10T00:00:00+09:00")
    ]
    client = TestClient(create_app())
    headers = {"X-Internal-Key": "internal-test-key"}
    path = "/internal/v1/inquiries/analyze"
    first = client.post(path, json=request.model_dump(mode="json"), headers=headers)
    assert first.status_code == 200
    result = first.json()["result"]
    assert result["analyzedPhotoIds"] == [27]
    assert result["photoGuidance"] == [{"photoId": 27, "target": "DISPLAY", "reason": "SMALL_TEXT"}]
    assert result["nextAction"]["action"] == "ASK_MORE_INFO"
    assert "글자가 작아" in result["reply"]["content"]
    assert "찍어 주세요" not in result["reply"]["content"]
    assert [
        (f["fieldKey"], f["value"], f["unconfirmedReason"], f["evidence"]["photoId"])
        for f in result["facts"]
    ] == [
        ("manufacturer", "린나이", None, 27),
        ("controller_model", "CTRL-1", None, 27),
        ("error_code", None, "PHOTO_UNREADABLE", 27),
    ]
    request.processedPhotoIds = [27]
    again = client.post(path, json=request.model_dump(mode="json"), headers=headers)
    assert again.json()["result"]["analyzedPhotoIds"] == []
    assert again.json()["result"]["photoGuidance"] == []
    assert fetch.call_count == 1
    aws.assert_not_called()

    request.processedPhotoIds = [25, 26]
    capped = client.post(path, json=request.model_dump(mode="json"), headers=headers)
    assert capped.status_code == 200
    assert capped.json()["result"]["photoGuidance"][0]["photoId"] == 27
    assert "글자가 작아" in capped.json()["result"]["reply"]["content"]
    assert "찍어 주세요" not in capped.json()["result"]["reply"]["content"]

    request.processedPhotoIds = []
    request.photos[0].imageUrl = URL.replace(BUCKET, "different")
    invalid = client.post(path, json=request.model_dump(mode="json"), headers=headers)
    assert invalid.status_code == 400 and fetch.call_count == 2


def test_corrupt_file_does_not_invoke_optional_format_plugins(monkeypatch):
    def unsupported(*args, **kwargs):
        raise ModuleNotFoundError("unexpected HEIF decoder")

    monkeypatch.setattr("PIL.Image.open", unsupported)
    assert decode_photo(b"corrupt-jpeg") is None


def _start_without_weights(stop):
    photo_vision.warm_vision = lambda _: None
    photo_vision._warm_child(stop)


def test_isolated_reader_survives_unsupported_input(monkeypatch):
    monkeypatch.setattr(photo_vision, "_warm_child", _start_without_weights)
    gif = BytesIO()
    Image.new("RGB", (1, 1)).save(gif, format="GIF")
    worker = photo_vision.PhotoWorker()
    try:
        worker.start()
        with pytest.raises(BusinessException) as exc:
            worker.read(gif.getvalue(), 12, lambda: 10)
        assert exc.value.error_code == ErrorCode.INVALID_INPUT
        result = worker.read(b"corrupt-jpeg", 13, lambda: 10)
        assert result.photoGuidance.photoId == 13
        assert result.photoGuidance.reason == "FILE_UNREADABLE"
    finally:
        worker.close()
