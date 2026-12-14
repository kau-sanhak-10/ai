import math
import re
from collections import Counter
from contextvars import ContextVar


def select(tokens, score, *, physical_values=False):
    from app.intake.vision_rules import MODEL_LABEL, SERIAL_LABEL, known_makers, label_value

    if len(known_makers(" ".join(t["text"] for t in tokens))) > 1:
        return None
    anchors = [t for t in tokens if MODEL_LABEL.search(t["text"])]
    if len(anchors) != 1:
        return None
    (caption,) = anchors
    if label_value(caption, [caption]) or SERIAL_LABEL.search(caption["text"]):
        return None
    alphabet = "A-Za-z0-9가-힣" if physical_values else "A-Za-z0-9"
    pattern = rf"(?=.*[A-Za-z])(?=.*[0-9])[{alphabet}][{alphabet} .()/+_-]{{3,59}}"
    values = [t for t in tokens if t is not caption and re.fullmatch(pattern, t["text"])]
    pairs = [(score(geometry(caption["bbox"], t["bbox"])), t) for t in values]
    plausible = [t for p, t in pairs if THRESHOLD <= p <= 1.0]
    return plausible[0] if len(plausible) == 1 else None


def install_plate_relation(vision, weights, *, physical_values=False, value_ocr=None):
    import torch

    if physical_values:
        from .caption_lookup import ocr_polygons
        from .families import normalize
        from .value_geometry import rectified_row
        from .value_span import isolated_recognizer, recognize_two_views

        alternate = isolated_recognizer(value_ocr) if value_ocr is not None else None

    with weights.open("rb") as file:
        net = torch.jit.load(file, map_location="cpu").eval()
    with torch.inference_mode():
        probe = net(torch.zeros(1, 5))
    if probe.shape != (1, 1) or not probe.isfinite().all():
        raise ValueError("learned nameplate relation requires one finite logit")
    state = ContextVar("v93_plate_relation", default=None)
    counts = Counter()

    @torch.inference_mode()
    def score(features):
        return net(torch.tensor([features])).sigmoid().item()

    old_tokens, old_extract = vision._ocr_tokens, vision.extract_with_text
    old_pixels = vision.extract_pixels

    def pixels(image, detector, reader, remaining, *args, **kwargs):
        local = dict(image=image, reader=reader, remaining=remaining, tokens=None)
        mark = state.set(local)
        try:
            return old_pixels(image, detector, reader, remaining, *args, **kwargs)
        finally:
            state.reset(mark)

    def tokens(image, reader):
        local = state.get()
        if local and image is local["image"]:
            if physical_values:
                result, local["quads"] = ocr_polygons(old_tokens, image, reader)
            else:
                result = old_tokens(image, reader)
            local["tokens"] = result
            return result
        return old_tokens(image, reader)

    def extract(detections, observed, visual=(), min_score=0.85):
        result = old_extract(detections, observed, visual, min_score)
        local = state.get()
        if (
            not local
            or local["tokens"] is not observed
            or result["model"] is not None
            or result["photo_type"] != "NAMEPLATE"
        ):
            return result
        counts["eligible_nameplate"] += 1
        usable = [t for t in observed if t["complete"] and t["score"] >= min_score]
        selected = select(usable, score, physical_values=physical_values)
        if not selected:
            counts["no_unique_relation"] += 1
            return result
        counts["selected_relation"] += 1
        image = local["image"]
        if physical_values and not selected["text"].isascii():
            quad = local["quads"].get(id(selected))
            if quad is None or (local["remaining"]() or 0.0) < 2.0:
                return result
            row = rectified_row(image, quad, precision=True)
            read = recognize_two_views(local["reader"], row[0]) if row is not None else None
            if (
                row is not None
                and alternate
                and (local["remaining"]() or 0.0) >= 2.0
                and (not read or normalize(read[0]) != normalize(selected["text"]))
            ):
                counts["physical_alternate_tried"] += 1
                read = recognize_two_views(local["reader"], row[0], recognizer=alternate)
            local["remaining"]()
            if not read or normalize(read[0]) != normalize(selected["text"]):
                counts["physical_read_disagrees"] += 1
                return result
            counts["physical_read_agrees"] += 1
            return {**result, "model": read[0]}
        bounds = tuple(round(a * n) for a, n in zip(selected["bbox"], image.size * 2, strict=True))
        if (
            min(bounds[2] - bounds[0], bounds[3] - bounds[1]) < 4
            or (local["remaining"]() or 0.0) < 2
        ):
            return result
        if not vision._corroborates_value_line(
            image.crop(bounds), local["reader"], selected["text"]
        ):
            counts["read_disagrees"] += 1
            return result
        local["remaining"]()
        counts["read_agrees"] += 1
        return {**result, "model": selected["text"]}

    vision.extract_pixels = pixels
    vision._ocr_tokens = tokens
    vision.extract_with_text = extract
    return counts


THRESHOLD = 0.90


def geometry(caption, value):
    a, b, c, d = caption
    x, y, u, v = value
    h = (d - b + v - y) / 2
    if h <= 0 or min(c - a, u - x, d - b, v - y) <= 0:
        raise ValueError("expected two nonempty rectangles")
    shift = (y + v - b - d) / (2 * h)
    gap = (x - c) / h
    reach = (x + u - a - c) / (2 * h)
    return [
        max(-4.0, min(gap, 12.0)),
        min(abs(shift), 8.0),
        min(abs(shift) / max(reach, 0.5), 4.0),
        min(max(reach, -8.0), 20.0),
        min(abs(math.log((v - y) / (d - b))), 4.0),
    ]
