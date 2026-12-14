import re
from collections import Counter, defaultdict
from contextvars import ContextVar

from .caption import SIZE, THRESHOLD, prepare


def candidates(usable, scope):
    from app.intake.vision_rules import MODEL_LABEL, known_makers
    from app.intake.vision_text import BOILER_WORDS, NEGATIVE, PLATE_WORDS, SPEC_UNITS, THERMOSTAT

    from .families import family_for, normalize

    text = " ".join(t["text"] for t in usable)
    if not (BOILER_WORDS.search(text) and len(known_makers(text)) <= 1):
        return []
    if any(rx.search(text) for rx in (NEGATIVE, THERMOSTAT, MODEL_LABEL)):
        return []
    compact = re.sub(r"\s+", "", text).upper()
    if (
        sum(word in compact for word in PLATE_WORDS) < 2
        or sum(bool(re.search(rx, text, re.I)) for rx in SPEC_UNITS) < 2
    ):
        return []
    return [
        t
        for t in usable
        if re.fullmatch(
            r"(?=.*[A-Za-z가-힣])(?=.*[0-9])[A-Za-z0-9가-힣][A-Za-z0-9가-힣 .()/+_-]{3,59}",
            t["text"],
        )
        and family_for(normalize(t["text"]), scope)
    ]


def choose(windows, probabilities):
    from .reader import _nameplate_overlap

    choices = sorted(
        (
            (score, box)
            for score, box in zip(probabilities, windows, strict=True)
            if THRESHOLD <= score <= 1.0
        ),
        reverse=True,
    )
    if not choices:
        return []
    best = choices[0][1]
    if any(not _nameplate_overlap(best, box) for _, box in choices[1:]):
        return []
    return [box for _, box in choices[:3]]


def ocr_polygons(old_tokens, image, reader):
    width, height = image.size
    seen = defaultdict(list)

    class ReaderWithGeometry:
        def predict(self, *args, **kwargs):
            for result in reader.predict(*args, **kwargs):
                data = result.json.get("res", result.json)
                quads = data.get("rec_polys")
                if quads is not None and len(quads) == len(data["rec_texts"]):
                    for raw, score, box, quad in zip(
                        data["rec_texts"], data["rec_scores"], data["rec_boxes"], quads, strict=True
                    ):
                        normalized = tuple(
                            float(v) / n for v, n in zip(box, (width, height) * 2, strict=True)
                        )
                        seen[raw.strip(), float(score), normalized].append(quad)
                yield result

    rows = old_tokens(image, ReaderWithGeometry())
    matched = {}
    for item in rows:
        quads = seen[item["text"], item["score"], tuple(item["bbox"])]
        if len(quads) == 1:
            matched[id(item)] = quads[0]
    return rows, matched


def install_caption_lookup(vision, weights):
    import numpy as np
    import torch
    from paddlex.inference.pipelines.components.common.crop_image_regions import CropByPolys
    from PIL import Image

    from app.intake.vision_rules import MODEL_LABEL, probability

    from .families import normalize, table
    from .value_span import recognize_two_views

    scope = [r["supported_family"] for r in table()]
    with weights.open("rb") as file:
        model = torch.jit.load(file, map_location="cpu").eval()
    with torch.inference_mode():
        probe = model(torch.zeros(1, 1, SIZE[1], SIZE[0]))
    if (
        probe.shape != (1,)
        or not probe.isfinite().all()
        or model.priors.ndim != 2
        or not 0 < model.priors.size(0) <= 32
        or model.priors.size(1) != 4
        or not model.priors.isfinite().all()
    ):
        raise ValueError("visual caption requires a finite logit and learned 4-coordinate windows")
    priors = model.priors.tolist()
    native_crop = CropByPolys(det_box_type="quad")
    state = ContextVar("v94_visual_caption", default=None)
    counts = Counter()
    old_tokens, old_pixels = vision._ocr_tokens, vision.extract_pixels

    def pixels(image, detector, reader, remaining, *args, **kwargs):
        local = dict(image=image, tokens=None, polygons={})
        mark = state.set(local)
        try:
            result = old_pixels(image, detector, reader, remaining, *args, **kwargs)
        finally:
            state.reset(mark)
        if (
            result.get("model")
            or result["photo_type"] not in {"BODY", "NAMEPLATE"}
            or not local["tokens"]
            or kwargs.get("nameplate_value_reader") is not None
            or len(args) >= 7
            and args[6] is not None
        ):
            return result
        usable = [t for t in local["tokens"] if t["complete"] and t["score"] >= 0.85]
        visible = candidates(usable, scope)
        if len(visible) != 1:
            return result
        counts["eligible"] += 1
        (value,) = visible
        windows = [window(prior, value["bbox"], image.size) for prior in priors]
        # ponytail: bounded learned templates; add a dense detector only if more real layouts fail.
        seen = {}
        for box in windows:
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            item = prepare(image, box)
            if item is not None:
                seen[tuple(box)] = item
        if not seen or (remaining() or 0.0) < 2:
            return result
        with torch.inference_mode():
            probabilities = model(torch.stack(list(seen.values()))).sigmoid().tolist()
        counts["windows"] += len(seen)
        chosen = choose(list(seen), probabilities)
        if not chosen:
            counts["no_visual_caption"] += 1
            return result
        counts["visual_caption"] += 1
        rec = getattr(getattr(reader, "paddlex_pipeline", None), "text_rec_model", None)
        if not callable(rec):
            return result

        def crop(box):
            return image.crop(tuple(round(a * n) for a, n in zip(box, image.size * 2, strict=True)))

        caption_chips = [np.array(crop(box).convert("RGB"))[:, :, ::-1].copy() for box in chosen]
        reads = [hit.json for hit in vision._recognize_crops(rec, caption_chips)]
        tokens = [r.get("res", r) for r in reads if isinstance(r, dict)]
        if not any(
            isinstance(r, dict)
            and probability(r.get("rec_score"))
            and r["rec_score"] >= 0.85
            and isinstance(r.get("rec_text"), str)
            and MODEL_LABEL.fullmatch(r["rec_text"].strip())
            for r in tokens
        ):
            counts["caption_ocr_disagrees"] += 1
            return result
        counts["caption_ocr_agrees"] += 1
        if (remaining() or 0.0) < 2:
            return result
        quad = local["polygons"].get(id(value))
        rgb = np.asarray(image)
        oriented = None
        if quad is not None and np.shape(quad) == (4, 2) and np.isfinite(quad).all():
            patches = native_crop(rgb[..., ::-1].copy(), [np.float32(quad)])
            if patches and patches[0].size:
                oriented = Image.fromarray(patches[0][..., ::-1].copy())
        if oriented is not None:
            counts["oriented_value"] += 1
        checked = recognize_two_views(
            reader, oriented if oriented is not None else crop(value["bbox"])
        )
        remaining()
        if not checked or normalize(checked[0]) != normalize(value["text"]):
            counts["value_ocr_disagrees"] += 1
            return result
        counts["value_ocr_agrees"] += 1
        return {**result, "model": value["text"]}

    def tokens(image, reader):
        local = state.get()
        if not local or image is not local["image"]:
            return old_tokens(image, reader)
        rows, local["polygons"] = ocr_polygons(old_tokens, image, reader)
        local["tokens"] = rows
        return rows

    vision.extract_pixels = pixels
    vision._ocr_tokens = tokens
    return counts


def window(pattern, value, size):
    inv = size[1] / size[0]
    h = value[3] - value[1]
    return [
        min(1.0, max(0.0, (value[1] + w * h if i % 2 else value[0] + w * h * inv)))
        for i, w in enumerate(pattern)
    ]
