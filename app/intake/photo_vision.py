"""S3 사진의 YOLO 영역과 한국어 OCR에서만 접수 항목을 추출한다."""

import multiprocessing
import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from functools import lru_cache
from http.client import HTTPSConnection
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageFilter, ImageOps, ImageStat
from PIL.Image import open as open_photo

from app.common.errors import BusinessException, ErrorCode
from app.core.config import Settings, get_settings
from app.intake.contracts import (
    Evidence,
    FieldKey,
    Photo,
    PhotoGuidance,
    RawObservation,
    Understanding,
)
from app.intake.vision_rules import extract
from app.intake.vision_text import extract_with_text, model_label_tokens, visual_regions

MAX_PHOTO_BYTES = 10_000_000
MAX_PIXELS = 32_000_000
MAKER_NAMES = {
    "KD_NAVIEN": "경동나비엔",
    "KITURAMI": "귀뚜라미",
    "RINNAI": "린나이",
    "DAESUNG": "대성쎌틱",
    "LOTTE": "롯데기공",
}
# 조절기 모델명 앞부분 -> 제조사 (공식 조절기 설명서 기준: 나비엔 NR-25S·40S·60DS·63S,
# 귀뚜라미 CTR-5700plus·7700·NCTR-70, 대성 DCR-11·21B·DR-100·240N·DSR-225E).
# 로고를 못 읽어도 조절기 모델명을 읽었으면 제조사를 채운다.
CONTROLLER_MAKERS = (
    (re.compile(r"N?CTR-?\d"), "KITURAMI"),
    (re.compile(r"NRM?-?\d"), "KD_NAVIEN"),
    (re.compile(r"(?:DCR|DSR|DR)-?\d"), "DAESUNG"),
)
CLASS_ALIASES = {
    "controller": "boiler_controller",
    "nameplate": "boiler_nameplate",
}
# ponytail: one download can overlap inference. Only the warmed worker decodes images
# and runs the models; both input slots stay occupied until their reads finish.
PHOTO_INPUT = ThreadPoolExecutor(max_workers=2, thread_name_prefix="photo-input")
PHOTO_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="photo")


def validate_s3_photo_url(url: str, bucket: str, region: str) -> None:
    if any(ord(ch) <= 32 or ord(ch) == 127 or ch == "\\" for ch in url):
        raise ValueError("사진 URL 문자가 올바르지 않습니다")
    parsed = urlsplit(url)
    endpoint = f"s3.{region}.amazonaws.com"
    same_bucket = (parsed.hostname == f"{bucket}.{endpoint}" and len(parsed.path) > 1) or (
        parsed.hostname == endpoint
        and parsed.path.startswith(f"/{bucket}/")
        and len(parsed.path) > len(bucket) + 2
    )
    query = parse_qs(parsed.query, max_num_fields=32)
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or parsed.fragment
        or not same_bucket
        or query.get("X-Amz-Algorithm") != ["AWS4-HMAC-SHA256"]
        or not re.fullmatch(r"[0-9a-fA-F]{64}", query.get("X-Amz-Signature", [""])[0])
        or len(query.get("X-Amz-Signature", [])) != 1
    ):
        raise ValueError("팀 S3 버킷의 임시 사진 URL만 허용합니다")


def fetch_photo(url: str, bucket: str, region: str, remaining: Callable[[], float]) -> bytes:
    validate_s3_photo_url(url, bucket, region)
    parsed = urlsplit(url)
    # TLS로 검증한 고정 AWS 호스트에 직접 GET한다. 프록시나 리디렉션은 따르지 않는다.
    connection = HTTPSConnection(parsed.hostname, timeout=min(5.0, remaining()))
    try:
        connection.request("GET", f"{parsed.path}?{parsed.query}")
        with connection.getresponse() as response:
            if response.status != 200:
                raise BusinessException(ErrorCode.AI_MODEL_ERROR)
            declared_length = response.length
            if declared_length is not None and declared_length > MAX_PHOTO_BYTES:
                raise BusinessException(ErrorCode.INVALID_INPUT)
            data = bytearray()
            while chunk := response.read1(min(65536, MAX_PHOTO_BYTES + 1 - len(data))):
                remaining()
                data.extend(chunk)
                if len(data) > MAX_PHOTO_BYTES:
                    raise BusinessException(ErrorCode.INVALID_INPUT)
            if declared_length is not None and len(data) != declared_length:
                raise BusinessException(ErrorCode.AI_MODEL_ERROR)
    finally:
        connection.close()
    return bytes(data)


def decode_photo(data: bytes) -> Image.Image | None:
    try:
        # Ultralytics replaces Image.open with a HEIF retry, even for corrupt JPEGs.
        with open_photo(BytesIO(data)) as original:
            # Read only frame zero of phone JPEGs with an auxiliary depth/gain image.
            if original.format not in {"JPEG", "MPO", "PNG"}:
                raise BusinessException(ErrorCode.INVALID_INPUT)
            # 12/16: 아이폰 4800만 화소 JPEG가 화소 한도에 걸려 그 턴 분석 전체가 실패했다.
            # JPEG는 줄여서 읽을 수 있으니(최대 1/8) 줄여 읽은 크기로 한도를 본다. PNG는 그대로.
            original.draft(None, (2048, 2048))
            if original.width * original.height > MAX_PIXELS:
                raise BusinessException(ErrorCode.INVALID_INPUT)
            # 방향 보정은 복사본을 만든다. 32MP 원본 두 장이 동시에 남지 않도록 먼저 줄인다.
            original.thumbnail((2048, 2048))
            image = ImageOps.exif_transpose(original)
            if image.mode == "RGB" and "transparency" not in image.info:
                return image
            rgb = Image.new("RGB", image.size, "white")
            rgba = image.convert("RGBA")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
            return rgb
    except Image.DecompressionBombError as exc:
        raise BusinessException(ErrorCode.INVALID_INPUT) from exc
    except (OSError, SyntaxError):
        # 받은 파일 자체가 깨진 경우에는 사진을 판독할 수 없지만 상담은 계속한다.
        return None


@lru_cache(maxsize=1)
def _engines(model_path: Path, prompts: Path | None, ocr_dir: Path, cpu_threads: int):
    detector_path = ocr_dir / "PP-OCRv5_mobile_det"
    reader_path = ocr_dir / "korean_PP-OCRv5_mobile_rec"
    for path in (model_path, *(p / "inference.pdiparams" for p in (detector_path, reader_path))):
        if not path.is_file():
            raise RuntimeError("사진 모델 파일이 배치되지 않았습니다")
    if prompts is not None and not prompts.is_file():
        raise RuntimeError("YOLOE 클래스 임베딩 파일이 배치되지 않았습니다")
    os.environ.setdefault("YOLO_AUTOINSTALL", "False")
    os.environ.setdefault("YOLO_OFFLINE", "true")
    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
    os.environ.setdefault("OMP_NUM_THREADS", str(cpu_threads))
    os.environ.setdefault("OPENBLAS_NUM_THREADS", str(cpu_threads))
    import cv2
    import torch
    from paddleocr import PaddleOCR
    from ultralytics import YOLO, YOLOE

    torch.set_num_threads(cpu_threads)
    cv2.setNumThreads(1)
    detector = YOLOE(str(model_path)) if prompts is not None else YOLO(str(model_path))
    if prompts is not None:
        detector.load_prompt_embeddings(prompts)
    names = {CLASS_ALIASES.get(name, name) for name in detector.names.values()}
    if (
        not {"boiler_body", "boiler_controller", "boiler_nameplate", "display", "brand_logo"}
        <= names
    ):
        raise RuntimeError("YOLO 가중치에 일로 사진 분석 클래스가 부족합니다")
    reader = PaddleOCR(
        text_detection_model_name="PP-OCRv5_mobile_det",
        text_detection_model_dir=str(detector_path),
        text_recognition_model_name="korean_PP-OCRv5_mobile_rec",
        text_recognition_model_dir=str(reader_path),
        device="cpu",
        cpu_threads=cpu_threads,
        enable_mkldnn=False,
        text_det_limit_type="max",
        text_det_limit_side_len=960,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
    )
    return detector, reader


def _inside(inner, outer):
    return all(
        (
            inner[0] >= outer[0] - 0.015,
            inner[1] >= outer[1] - 0.015,
            inner[2] <= outer[2] + 0.015,
            inner[3] <= outer[3] + 0.015,
        )
    )


def unreadable_target(
    image: Image.Image, result: dict, detections: list, tokens: list
) -> dict | None:
    photo_type = result["photo_type"]
    if photo_type in {"NOT_BOILER", "UNKNOWN"}:
        return {"target": "UNKNOWN", "reason": "TARGET_NOT_VISIBLE"}
    if photo_type == "CONTROLLER":
        # 판독된 숫자·온도만 있는 정상 표시창은 실패나 오류로 취급하지 않는다.
        if result.get("display_text") or result.get("error_code"):
            return None
        target, box_type = "DISPLAY", "display"
    else:
        if result.get("model"):
            return None
        target, box_type = "LABEL", "boiler_nameplate"
    box = max(
        (d for d in detections if d["class"] == box_type and d.get("score", 0.5) >= 0.5),
        key=lambda d: d.get("score", 0.5),
        default=None,
    )
    bounds = box["bbox"] if box else ([0, 0, 1, 1] if photo_type == "NAMEPLATE" else None)
    if not bounds:
        return {"target": target, "reason": "TARGET_NOT_VISIBLE"}
    scale = min(960 / max(image.size), 1)
    text_heights = [
        (t["bbox"][3] - t["bbox"][1]) * image.height * scale
        for t in tokens
        if _inside(t["bbox"], bounds)
    ]
    if bounds[2] - bounds[0] < 0.18 or (text_heights and max(text_heights) < 14):
        return {"target": target, "reason": "SMALL_TEXT"}
    gray = image.crop(
        tuple(round(n * d) for n, d in zip(bounds, image.size * 2, strict=True))
    ).convert("L")
    gray.thumbnail((384, 384))
    if min(gray.size) > 4:
        low, high = gray.getextrema()
        edges = gray.filter(ImageFilter.FIND_EDGES).crop((1, 1, gray.width - 1, gray.height - 1))
        # ponytail: edge strength only suggests blur; calibrate on labeled phone photos.
        if high - low >= 25 and ImageStat.Stat(edges).var[0] < 45:
            return {"target": target, "reason": "BLUR_LIKELY"}
    return {"target": target, "reason": "UNREADABLE"}


def extract_pixels(
    image: Image.Image, detector, reader, remaining: Callable[[], float], cpu_threads: int
) -> dict:
    """YOLO 영역과 OCR 상자의 좌표를 같은 사진 위에서 대조한다."""
    import numpy as np
    import torch

    width, height = image.size
    remaining()
    # 워밍업과 요청 처리는 다른 스레드에서 실행될 수 있다.
    if torch.get_num_threads() != cpu_threads:
        torch.set_num_threads(cpu_threads)
    output = detector.predict(source=image, conf=0.15, imgsz=640, device="cpu", verbose=False)[0]
    detections = []
    for box in output.boxes:
        a, b, c, d = box.xyxy[0].tolist()
        bounds = [
            max(0.0, a / width),
            max(0.0, b / height),
            min(1.0, c / width),
            min(1.0, d / height),
        ]
        if bounds[0] < bounds[2] and bounds[1] < bounds[3]:
            label = output.names[int(box.cls[0].item())]
            detections.append(
                {
                    "class": CLASS_ALIASES.get(label, label),
                    "bbox": bounds,
                    "score": float(box.conf[0].item()),
                }
            )

    strong = [d for d in detections if d["score"] >= 0.50]
    objects = [d for d in strong if d["class"] in {"boiler_body", "boiler_controller"}]
    plates = [d for d in strong if d["class"] == "boiler_nameplate"]
    negatives = [d for d in strong if d["class"] in {"gas_meter", "water_meter", "ac_remote"}]
    targets = objects or plates
    if negatives or len(targets) > 1:
        result = extract(
            {
                "object_type": "UNKNOWN",
                "photo_type": "NOT_BOILER" if negatives and not targets else "UNKNOWN",
                "regions": [],
            }
        )[0]
        return {**result, "guidance": unreadable_target(image, result, detections, [])}

    remaining()
    # ponytail: one bounded OCR pass, then match text boxes to YOLO regions.
    # Consider crop re-reading only after the common request deadline is measured on Dev.
    tokens = []
    for result in reader.predict(input=np.asarray(image)[:, :, ::-1].copy()):
        rec = result.json
        rec = rec.get("res", rec)
        for raw, score, coords in zip(
            rec["rec_texts"], rec["rec_scores"], rec["rec_boxes"], strict=True
        ):
            a, b, c, d = (float(point) for point in coords)
            if raw.strip() and 1 < a < c < width - 1 and 1 < b < d < height - 1:
                tokens.append(
                    {
                        "text": raw.strip(),
                        "score": float(score),
                        "complete": True,
                        "bbox": [a / width, b / height, c / width, d / height],
                    }
                )
    remaining()
    if targets:
        target = targets[0]["class"]
        controller = target == "boiler_controller"
        region_types = {
            "brand_logo": "controller_logo" if controller else "body_logo",
            "display": "display",
            **({} if controller else {"boiler_nameplate": "nameplate"}),
        }
        regions = [
            {
                "kind": region_types[d["class"]],
                "bbox": d["bbox"],
                "id": str(i),
                "texts": [t for t in tokens if _inside(t["bbox"], d["bbox"])],
            }
            for i, d in enumerate(detections)
            if d["class"] in region_types and _inside(d["bbox"], targets[0]["bbox"])
        ]
        if controller:
            controller_text = [
                t
                for t in tokens
                if _inside(t["bbox"], targets[0]["bbox"])
                and not any(
                    _inside(t["bbox"], d["bbox"]) for d in detections if d["class"] == "display"
                )
            ]
            labels = model_label_tokens(controller_text)
            if labels:
                regions.append(
                    {
                        "kind": "controller_label",
                        "bbox": targets[0]["bbox"],
                        "id": "controller_label",
                        "texts": labels,
                    }
                )
        photo_type = {
            "boiler_controller": "CONTROLLER",
            "boiler_body": "BODY",
            "boiler_nameplate": "NAMEPLATE",
        }[target]
        primary = extract(
            {
                "object_type": "BOILER_CONTROLLER" if controller else "BOILER",
                "photo_type": photo_type,
                "regions": regions,
            }
        )[0]
        if any(primary[key] for key in ("manufacturer", "model", "controller_model", "error_code")):
            return {**primary, "guidance": unreadable_target(image, primary, detections, tokens)}
    visual = visual_regions(image)
    result = extract_with_text(detections, tokens, visual)
    return {**result, "guidance": unreadable_target(image, result, detections + visual, tokens)}


def controller_maker(controller_model: str | None) -> str | None:
    """조절기 모델명 앞부분으로 제조사 코드를 찾는다. 모르는 이름이면 None."""
    if not controller_model:
        return None
    text = re.sub(r"\s+", "", controller_model).upper()
    return next((maker for pattern, maker in CONTROLLER_MAKERS if pattern.match(text)), None)


def photo_observations(result: dict, photo_id: int) -> Understanding:
    guidance = result.get("guidance")
    photo_guidance = PhotoGuidance(photoId=photo_id, **guidance) if guidance else None
    keys: tuple[FieldKey, ...] = ("manufacturer", "model", "error_code")
    if result["photo_type"] == "NOT_BOILER":
        return Understanding(photoGuidance=photo_guidance)
    if result["photo_type"] == "CONTROLLER":
        keys = ("manufacturer", "controller_model", "error_code")
    observations = []
    for key in keys:
        value = result[key]
        if key == "manufacturer":
            value = MAKER_NAMES.get(value)
        elif (
            key in {"model", "controller_model"}
            and value
            and (
                len(value) > 60
                or (key == "controller_model" and re.search(r"\d[Oo]\w", value))
                or not re.search(r"[A-Za-z가-힣]", value)
                or not re.search(r"\d", value)
                or re.search(r"문의|고객센터|(?<![A-Z])A\s*/\s*S(?![A-Z])", value, re.I)
            )
        ):
            value = None
        observations.append(
            RawObservation(
                fieldKey=key,
                value=value,
                source="PHOTO",
                evidence=Evidence(photoId=photo_id),
                unconfirmedReason=None if value else "PHOTO_UNREADABLE",
            )
        )
    fields = {item.fieldKey: index for index, item in enumerate(observations)}
    if (
        "controller_model" in fields
        and not observations[fields["manufacturer"]].value
        and (maker := controller_maker(observations[fields["controller_model"]].value))
    ):
        observations[fields["manufacturer"]] = observations[fields["manufacturer"]].model_copy(
            update={"value": MAKER_NAMES[maker], "unconfirmedReason": None}
        )
    return Understanding(observations=observations, photoGuidance=photo_guidance)


def analyze_photo(
    photo: Photo, remaining: Callable[[], float], *, settings: Settings, worker=None
) -> Understanding:
    assert settings.photo_s3_bucket and settings.photo_yolo_model and settings.photo_ocr_models_dir
    remaining()
    data = fetch_photo(
        photo.imageUrl, settings.photo_s3_bucket, settings.photo_s3_region, remaining
    )
    remaining()
    if worker is not None:
        return PHOTO_WORKER.submit(worker.read, data, photo.photoId, remaining).result()
    return PHOTO_WORKER.submit(_read_photo, data, photo.photoId, settings, remaining).result()


def _read_photo(data: bytes, photo_id: int, settings: Settings, remaining: Callable[[], float]):
    remaining()
    image = decode_photo(data)
    remaining()
    if image is None:
        return Understanding(
            photoGuidance=PhotoGuidance(
                photoId=photo_id, target="UNKNOWN", reason="FILE_UNREADABLE"
            )
        )
    if settings.photo_optics_dir:
        from app.intake.optics import load

        return load(settings.photo_optics_dir, settings.photo_lcd_dir)(image, photo_id, remaining)
    detector, reader = _engines(
        settings.photo_yolo_model,
        settings.photo_yolo_prompts,
        settings.photo_ocr_models_dir,
        settings.photo_cpu_threads,
    )
    result = extract_pixels(image, detector, reader, remaining, settings.photo_cpu_threads)
    remaining()
    return photo_observations(result, photo_id)


def warm_vision(settings: Settings) -> None:
    assert settings.photo_yolo_model and settings.photo_ocr_models_dir
    if settings.photo_optics_dir:
        from app.intake.optics import load

        load(settings.photo_optics_dir, settings.photo_lcd_dir)
        return
    detector, reader = _engines(
        settings.photo_yolo_model,
        settings.photo_yolo_prompts,
        settings.photo_ocr_models_dir,
        settings.photo_cpu_threads,
    )
    extract_pixels(
        Image.new("RGB", (640, 640), "white"),
        detector,
        reader,
        lambda: None,
        settings.photo_cpu_threads,
    )


def _warm_child(stop):
    global _stop
    _stop = stop
    warm_vision(get_settings())


def _child_read(data, photo_id, deadline):
    def remaining():
        left = deadline - time.monotonic()
        if left <= 0 or _stop.is_set():
            raise TimeoutError("사진 판독 요청 종료")
        return left

    try:
        return _read_photo(data, photo_id, get_settings(), remaining)
    except BusinessException as exc:
        return exc.error_code


class PhotoWorker:
    """Run native OCR outside the API interpreter. Only PHOTO_WORKER calls read."""

    def __init__(self):
        self.ctx = multiprocessing.get_context("spawn")
        self.pool = None

    def start(self):
        self.stop = self.ctx.Event()
        self.pool = ProcessPoolExecutor(
            1, mp_context=self.ctx, initializer=_warm_child, initargs=(self.stop,)
        )
        self.pool.submit(os.getpid).result()

    def close(self):
        if self.pool is not None:
            self.stop.set()
            self.pool.shutdown(cancel_futures=True)
            self.pool = None

    def read(self, data, photo_id, remaining):
        deadline = time.monotonic() + remaining()
        try:
            if self.pool is None:
                self.start()
            remaining()
            self.stop.clear()
            job = self.pool.submit(_child_read, data, photo_id, deadline)
            try:
                while not job.done():
                    wait([job], timeout=min(0.1, remaining()))
            except TimeoutError:
                self.stop.set()
                wait([job])
                raise
            result = job.result()
        except BrokenProcessPool:
            self.close()
            raise
        remaining()
        if isinstance(result, ErrorCode):
            raise BusinessException(result)
        return result
