import re
from collections import Counter
from contextvars import ContextVar
from pathlib import Path

_CLASSES = {"model_caption", "model_value", "model_field"}

_KOREAN_LABEL = re.compile(r"^모\s*델\s*명")


def _select_field(vision, rows):
    from app.intake.vision_rules import bbox_valid

    # Match the app's same-panel duplicate defense, but never merge different fields.
    if len(rows) >= 8 or any(
        row["class"] not in _CLASSES or not bbox_valid(row["bbox"]) for row in rows
    ):
        return None
    boxes = {}
    for label in _CLASSES:
        candidates = sorted(
            (row for row in rows if row["class"] == label), key=lambda row: -row["score"]
        )
        if not candidates:
            return None
        best, *rest = [row["bbox"] for row in candidates]
        if not all(vision._same_panel(best, box) for box in rest):
            return None
        boxes[label] = best
    field, caption, value = (
        boxes[name] for name in ("model_field", "model_caption", "model_value")
    )
    if not all(vision._inside(component, field, margin=0) for component in (caption, value)):
        return None
    return field, caption, value


def _compact_result(vision, tokens, known_plate, caption, value, *, reject=None):
    from app.intake.vision_rules import known_makers, label_value

    def unconfirmed(reason):
        if reject is not None:
            reject(reason)
        return None

    usable = [token for token in tokens if token["complete"] and token["score"] >= 0.85]
    _, description, _ = vision.classify([], usable)
    if description in {"CONTROLLER", "NOT_BOILER"}:
        return unconfirmed("other_device")
    if not known_plate and description != "NAMEPLATE":
        return unconfirmed("no_independent_boiler_context")
    if len(known_makers(" ".join(token["text"] for token in usable))) > 1:
        return unconfirmed("multiple_makers")

    anchors = [token for token in usable for _ in vision.MODEL_LABEL.finditer(token["text"])]
    if len(anchors) != 1:
        return unconfirmed("caption_missing" if not anchors else "ambiguous_caption")
    (anchor,) = anchors
    if not _KOREAN_LABEL.match(anchor["text"]) or not vision._nameplate_overlap(
        anchor["bbox"], caption
    ):
        return unconfirmed("caption_outside_learned_box")
    # Require the existing same-line parser to agree before any geometric filtering.
    # An alternative neighboring token cannot be hidden by our narrower crop geometry.
    printed = label_value(anchor, usable)
    labels = [
        t for t in vision.model_label_tokens(usable) if t is anchor or vision.overlap(t, value)
    ]
    result, audit = vision.extract(
        {
            "photo_type": "NAMEPLATE",
            "object_type": "BOILER",
            "regions": [
                {
                    "id": "learned_compact_field",
                    "kind": "nameplate",
                    "bbox": [0, 0, 1, 1],
                    "texts": labels,
                }
            ],
        }
    )
    if (
        not printed
        or result["model"] != printed
        or not vision._same_nameplate_value(labels, printed, value)
    ):
        return unconfirmed("same_row_value_unconfirmed")
    if any(w.startswith("CONFLICTING_") for w in audit["warnings"]):
        return unconfirmed("conflicting_text")
    return {**result, "guidance": None}


def _pixels(bounds, size):
    return tuple(round(p * n) for p, n in zip(bounds, size * 2, strict=True))


def _verified_visual_caption(
    vision, image, reader, tokens, known_plate, caption, value, classifier
):
    from app.intake.vision_rules import known_makers

    usable = [t for t in tokens if t["complete"] and t["score"] >= 0.85]
    _, description, _ = vision.classify([], usable)
    if (
        description in {"CONTROLLER", "NOT_BOILER"}
        or not known_plate
        and description != "NAMEPLATE"
    ):
        return None
    if any(vision.MODEL_LABEL.search(t["text"]) for t in usable):
        return None
    if len(known_makers(" ".join(t["text"] for t in usable))) > 1:
        return None
    x, y, z, w = caption
    a, b, c, d = value
    shorter = min(w - y, d - b)
    if a < z - 0.01 or min(w, d) - max(y, b) < 0.50 * shorter:
        return None
    selected = [t for t in usable if vision._nameplate_overlap(t["bbox"], value)]
    if len(selected) != 1:
        return None
    raw = selected[0]["text"]
    if not re.fullmatch(r"(?=.*[A-Za-z])(?=.*[0-9])[A-Za-z0-9][A-Za-z0-9 ./_()+-]{1,59}", raw):
        return None
    if not classifier(image, caption) or not vision._corroborates_value_line(
        image.crop(_pixels(value, image.size)), reader, raw
    ):
        return None
    result, audit = vision.extract(
        {
            "photo_type": "NAMEPLATE",
            "object_type": "BOILER",
            "regions": [
                {
                    "id": "learned_caption_role",
                    "kind": "nameplate",
                    "bbox": [0, 0, 1, 1],
                    "texts": usable,
                }
            ],
        }
    )
    if any(w.startswith("CONFLICTING_") for w in audit["warnings"]):
        return None
    # Only the real, corroborated model value is returned. A visual role is not OCR text.
    return {**result, "model": raw, "guidance": None}


def _field_has_generic_plate(vision, known_plate, bounds, size, plates):
    field = [px / n for px, n in zip(bounds, size * 2, strict=True)]
    return known_plate and len(plates) == 1 and vision._inside(field, plates[0], margin=0)


def _read_compact_field(
    vision,
    locator,
    image,
    box,
    reader,
    known_plate,
    remaining,
    *,
    generic_plates=None,
    panel_context=False,
    field_imgsz=None,
    reject=None,
    classifier=None,
    recover_panel=None,
):
    remaining()
    full_frame = generic_plates is not None
    panel = image if full_frame else image.crop(_pixels(box, image.size))
    if panel.width < 40 or panel.height < 32:
        return None, "panel_size"
    output = locator.predict(
        source=panel,
        conf=0.50,
        imgsz=field_imgsz or (640 if full_frame else 512),
        device="cpu",
        max_det=8,
        verbose=False,
    )[0]
    selected = _select_field(vision, vision._detections(output, *panel.size))
    del output
    if selected is None:
        return None, "field_unusable"
    field, caption, value = selected
    bounds = _pixels(field, panel.size)
    field_width, field_height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    if field_width < 40 or field_height < 12 or field_height > 0.35 * panel.height:
        return None, "field_size"
    if full_frame:
        known_plate = _field_has_generic_plate(
            vision, known_plate, bounds, panel.size, generic_plates
        )
    if panel_context:
        from app.intake.vision_rules import bbox_valid

        if not bbox_valid(box) or not vision._inside(field, box, margin=0):
            return None, "field_outside_panel"
        # The panel supplies OCR pixels, not proof; keep the independent text/generic gate.
        bounds = _pixels(box, panel.size)
    chip = panel.crop(bounds)

    def coords(region):
        return [
            (p * n - o) / d
            for p, n, o, d in zip(
                region, panel.size * 2, bounds[:2] * 2, chip.size * 2, strict=True
            )
        ]

    remaining()
    tokens = vision._ocr_tokens(chip, reader)
    caption, value = coords(caption), coords(value)
    result = _compact_result(vision, tokens, known_plate, caption, value, reject=reject)
    if result is None and classifier is not None:
        remaining()
        result = _verified_visual_caption(
            vision, chip, reader, tokens, known_plate, caption, value, classifier
        )
        if result is not None:
            remaining()
            return result, "learned_caption_accepted"
    if result is None and panel_context and recover_panel is not None:
        result = recover_panel(chip, tokens)
        if result is not None:
            return result, "native_context_reused"
    remaining()
    return result, "accepted" if result is not None else "field_unconfirmed"


def install_compact_field(
    vision,
    field_weights,
    *,
    full_frame=False,
    panel_context=False,
    field_imgsz=None,
    caption_weights=None,
):
    """Detect a compact printed field on the source frame or plate panel."""

    from . import load_detector

    if panel_context and not full_frame:
        raise ValueError("panel context requires a full-frame field detector")
    if field_imgsz is not None and (not full_frame or field_imgsz not in (640, 832)):
        raise ValueError("field size override is limited to matched 640/832 full-frame comparisons")
    weights = Path(field_weights)
    if not weights.is_file():
        raise ValueError("compact reader requires an existing three-class field checkpoint")
    model = load_detector(weights)
    classifier = None
    if caption_weights:
        import torch

        from .caption import THRESHOLD, prepare

        with caption_weights.open("rb") as file:
            caption_net = torch.jit.load(file, map_location="cpu").eval()

        def classifier(image, bbox):
            pixels = prepare(image, bbox)
            if pixels is None:
                return False
            with torch.inference_mode():
                probability = float(caption_net(pixels[None]).sigmoid().item())
            return THRESHOLD <= probability <= 1.0

    names = model.names
    if model.task != "detect" or len(names) != len(_CLASSES) or set(names.values()) != _CLASSES:
        raise ValueError("compact reader requires exact caption/value/field detection classes")
    previous = vision._bounded_panel
    counts = Counter()

    def rejected(reason):
        counts[f"rejected:{reason}"] += 1

    frame_evidence = ContextVar("compact_field_generic_evidence", default=None)
    if full_frame:
        original_extract = vision.extract_pixels

        def extract_pixels(image, detector, *args, **kwargs):
            plates = []

            class ObservedDetector:
                def predict(self, **request):
                    output = detector.predict(**request)
                    if request.get("source") is image and hasattr(output[0], "boxes"):
                        plates.extend(
                            d["bbox"]
                            for d in vision._detections(output[0], *image.size)
                            if d["class"] == "boiler_nameplate" and d["score"] >= 0.50
                        )
                    return output

            context_token = frame_evidence.set((image, plates))
            try:
                return original_extract(image, ObservedDetector(), *args, **kwargs)
            finally:
                frame_evidence.reset(context_token)

        vision.extract_pixels = extract_pixels

    def bounded_panel(
        image,
        box,
        reader,
        *,
        row_locator=None,
        known_plate=False,
        value_reader=None,
        remaining=None,
        recover_panel=None,
    ):
        # Do not bypass any configured specialist reader's corroboration requirements.
        frame = frame_evidence.get() if full_frame else None
        if (
            value_reader is None
            and remaining is not None
            and (not full_frame or frame and frame[0] is image)
        ):
            result, reason = _read_compact_field(
                vision,
                model,
                image,
                box,
                reader,
                known_plate,
                remaining,
                generic_plates=frame[1] if frame else None,
                panel_context=panel_context,
                field_imgsz=field_imgsz,
                reject=rejected,
                classifier=classifier,
                recover_panel=recover_panel,
            )
            counts[f"panel_context:{reason}" if panel_context else reason] += 1
            if result is not None:
                return result
        return previous(
            image,
            box,
            reader,
            row_locator=row_locator,
            known_plate=known_plate,
            value_reader=value_reader,
            remaining=remaining,
        )

    vision._bounded_panel = bounded_panel
    return counts
