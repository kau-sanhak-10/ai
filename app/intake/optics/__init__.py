"""Single, immutable boiler OCR release. All weights are checked before deserialization."""

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from PIL import Image

MANIFEST_SHA256 = "0b0561c5f032cd4b2bf0546646a25a831d260692878837a644a912ba08183d0b"
FUSED_MANIFEST_SHA256 = "1b5f7beeea9da2de2fc7ef91597070eb99ac33d252240de5363cd21fce50862b"


def verify_assets(root: Path):
    manifest = (root / "sha256.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() not in (MANIFEST_SHA256, FUSED_MANIFEST_SHA256):
        raise ValueError("일로 사진 모델 목록이 현재 서버 버전과 다릅니다")
    for name, expected in json.loads(manifest).items():
        with (root / name).open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != expected:
                raise ValueError(f"사진 모델 파일 불일치: {name}")


def _release_frames(predictor):
    # Ultralytics keeps the last customer photo on every detector after yielding results.
    predictor.batch = predictor.results = predictor.dataset = None


def load_detector(path):
    from ultralytics import YOLO

    detector = YOLO(str(path))
    detector.add_callback("on_predict_end", _release_frames)
    return detector


def _panel_batch(read, sampler):
    # Serialized by the same lock as full-image OCR.
    def run(*args, **kwargs):
        original = sampler.batch_size
        sampler.batch_size = 12
        try:
            return read(*args, **kwargs)
        finally:
            sampler.batch_size = original

    return run


@lru_cache(maxsize=1)
def load(root: Path, lcd_dir: Path | None = None):
    verify_assets(root)
    import torch

    # No per-shape profiling graphs on the memory-limited CPU worker.
    with torch.jit.optimized_execution(False):
        read = _build_reader(root, lcd_dir)

    def analyze(image, photo_id, remaining):
        if torch.get_num_threads() != 1:
            torch.set_num_threads(1)
        import gc

        try:
            with torch.jit.optimized_execution(False):
                return read(image, photo_id, remaining)
        finally:
            # Nested detector callbacks can retain full-sized frames until cycle collection.
            gc.collect()

    return analyze


def _build_reader(root: Path, lcd_dir: Path | None = None):
    import numpy as np
    from paddleocr import TextRecognition

    from app.intake.photo_vision import _engines

    from .caption_lookup import install_caption_lookup
    from .compact_field import install_compact_field
    from .controller_route import install_controller_route
    from .glyph_ocr import load_glyph_ocr
    from .lcd import compensate_dim, load_lcd, read_panel, unsafe_fallback
    from .lcd_banks import install_bank_glyph
    from .learned_display import load_display_locator, load_display_reader
    from .left_lamp import install_left_lamp
    from .normal_lamps import install_normal_lamps
    from .plate_fields import install_plate_fields
    from .plate_relation import install_plate_relation
    from .reader import PhotoReader, _nameplate_locator
    from .scope_output import install_scope_output
    from .state_cues import install_state_cue

    def weight(key):
        return root / (key + ".pt")

    models = root / "models"
    detector, reader = _engines(
        models / "yoloe-26n-seg.pt", models / "boiler-yoloe26n-prompts.npz", models, 1
    )
    detector.add_callback("on_predict_end", _release_frames)
    name = "korean_PP-OCRv5_mobile_rec"
    fast = TextRecognition(
        model_name=name,
        model_dir=str(models / name),
        device="cpu",
        cpu_threads=1,
        enable_mkldnn=True,
        engine="paddle_static",
        engine_config={"run_mode": "mkldnn", "cpu_threads": 1},
    )
    rec = reader.paddlex_pipeline.text_rec_model
    if fast.paddlex_predictor.post_op.character != rec.post_op.character:
        raise ValueError("명판 OCR 문자표 불일치")
    fast.predict(np.zeros((48, 320, 3), dtype=np.uint8), batch_size=1)
    rec.runner = fast.paddlex_predictor.runner
    vision = PhotoReader()
    install_state_cue(
        vision,
        weight("state_cue"),
        fusion_checkpoint=weight("state_fusion"),
        visual_supplement=weight("state_visual_supplement"),
    )
    banks = install_bank_glyph(
        vision,
        weight("bank_glyph"),
        root / "bank_glyph_ocr",
        weight("glyph_region"),
        full_slots=True,
        fallback_checkpoint=weight("bank_fallback"),
        complement=True,
        oblique_checkpoint=weight("oblique_bank"),
        native_mask_checkpoint=weight("bank_mask_fallback"),
        numeric_checkpoint=weight("numeric_glyph_fallback"),
        row_recognizer=root / "lcd_row_recognizer",
        row_fragments=True,
        numeric_midscale=True,
        whole_fault_row_checkpoint=weight("extent"),
    )
    install_controller_route(
        vision,
        weight("controller_route"),
        weight("display"),
        recover_conflict=True,
        nms_iou=0.5,
        display_disambiguation=weight("controller_display_disambiguation"),
        partial_words=(weight("partial_lcd_words0"), weight("partial_lcd_words1")),
    )
    install_compact_field(
        vision, weight("compact_field"), full_frame=True, panel_context=True, field_imgsz=640
    )
    install_plate_relation(
        vision, weight("plate_relation"), physical_values=True, value_ocr=root / "caption_value_ocr"
    )
    install_caption_lookup(vision, weight("caption_lookup"))
    install_plate_fields(
        vision,
        visual_caption=weight("caption_verifier"),
        merged_span=weight("caption_value_span"),
        value_ocr=root / "caption_value_ocr",
        native_edge=True,
    )
    install_plate_fields(
        vision,
        weight("native_fields"),
        tight_panel=True,
        native_caption=weight("caption_verifier"),
        early_heating_specs=True,
        disjoint_meter_plate=True,
        supplemental_caption=weight("native_supplemental_caption"),
        reuse_panel_context=True,
        supplemental_context_ocr=_panel_batch(vision._ocr_tokens, rec.batch_sampler),
        attached_fascia=(weight("attached_fascia0"), weight("attached_fascia1")),
    )
    install_left_lamp(vision, root / "numeric_left_lamp", weight("numeric_glyph_fallback"), banks)
    install_normal_lamps(
        vision,
        root / "normal_lamps",
        weight("normal_lamp_body"),
        weight("controller_route"),
        weight("display"),
        operation=root / "dr100_operation",
        dual_temperatures=True,
    )
    install_scope_output(vision, native_recheck=True)
    if lcd_dir:
        from .value_span import isolated_recognizer

        vision.caption_value_reader = isolated_recognizer(root / "caption_value_ocr")
    vision._bounded_panel = _panel_batch(vision._bounded_panel, rec.batch_sampler)
    state = load_display_reader(weight("state"))
    display = load_display_locator(weight("display"))
    glyph = vision.glyph(load_glyph_ocr(weight("glyph_region"), root / "glyph_ocr"), reader)
    panel = _nameplate_locator(weight("panel"), "boiler_nameplate")
    row = _nameplate_locator(weight("row"), "model_value")
    glyph.warm()
    vision.recognize_display(state, Image.new("RGB", (128, 48)), (0, 0, 1, 1), glyph)
    blank = Image.new("RGB", (640, 640), "white")
    vision._display_detections(blank, display)
    for locator in (panel, row):
        vision._nameplate_detections(blank, locator)
    vision.extract_pixels(blank, detector, reader, lambda: None, 1)
    lcd = load_lcd(lcd_dir) if lcd_dir else None

    def analyze(image, photo_id, remaining):
        adjusted = False
        if lcd:
            scene = compensate_dim(image)
            adjusted = scene is not image
            candidate = read_panel(vision, scene, reader, remaining, lcd, display, original=image)
            del scene
            if candidate is not None:
                remaining()
                return vision.photo_observations(candidate, photo_id)
        result = vision.extract_pixels(
            image,
            detector,
            reader,
            remaining,
            1,
            state,
            display,
            glyph,
            nameplate_locator=panel,
            nameplate_inner_locator=row,
        )
        remaining()
        # A fallback must not turn an unmarked room temperature into a fault.
        if lcd and result["photo_type"] == "CONTROLLER":
            if adjusted:
                result = {**result, "controller_model": None}
            code = result.get("error_code") or ""
            marker = str(result.get("display_text") or "").upper()
            if unsafe_fallback(code, marker):
                result = {
                    **result,
                    "error_code": None,
                    "guidance": result.get("guidance")
                    or {"target": "DISPLAY", "reason": "UNREADABLE"},
                }
        return vision.photo_observations(result, photo_id)

    return analyze
