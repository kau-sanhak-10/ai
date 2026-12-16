import json
import re
from contextvars import ContextVar
from functools import wraps
from itertools import combinations

TEMPERATURE = re.compile(r"(?:현재|설정|희망|실내)\s*온도|°\s*C|℃")


def eligible(result, decisions):
    return (
        len(decisions) == 1
        and decisions[0][1:] == ("UNKNOWN", None)
        and result["photo_type"] == "CONTROLLER"
        and not result.get("error_code")
        and result.get("controller_model") in {"NR-15S", "NR-20S"}
    )


def install_left_lamp(vision, artifact, numeric_weights, counts):
    import numpy as np
    import torch

    from .glyph_ocr import GlyphOCR
    from .indicator_geometry import pixel_tile, project
    from .lcd_banks import numeric_agreement
    from .learned_display import _display_input, display_code

    report = json.loads((artifact / "report.json").read_text(encoding="utf-8"))
    signatures = [(x["group"], x["automatic"]) for x in report["geometry"] if x["automatic"]]
    if len({g for g, _ in signatures}) < 2:
        raise ValueError("lamp geometry requires different supervised capture groups")
    with (artifact / "left_lamp.pt").open("rb") as f:
        lamp = torch.jit.load(f, map_location="cpu").eval()
    with numeric_weights.open("rb") as f:
        digits = torch.jit.load(f, map_location="cpu").eval()
    current = ContextVar("left_lamp", default=None)
    extract, recognize, tokens = vision.extract_pixels, vision.recognize_display, vision._ocr_tokens

    @wraps(recognize)
    def capture(reader, image, box, glyph_ocr=None, **kwargs):
        state, code = recognize(reader, image, box, glyph_ocr, **kwargs)
        ctx = current.get()
        if ctx is not None and ctx["image"] is image and glyph_ocr is not None:
            ctx["decisions"].append((box, state, code))
            ctx["recognizer"] = getattr(glyph_ocr, "stock", glyph_ocr).recognizer
        return state, code

    @wraps(tokens)
    def capture_words(image, *args, **kwargs):
        found = tokens(image, *args, **kwargs)
        ctx = current.get()
        if ctx is not None and ctx["image"] is image:
            ctx["tokens"].extend(found)
        return found

    def lamp_boxes(image, window):
        found = []
        for group, shape in signatures:
            box = project(window, shape)
            if not (
                window[0] < box[0] < box[2] < (window[0] + window[2]) / 2
                and window[3] < box[1] < box[3] <= 1.0
            ):
                continue
            rgb = (
                np.asarray(
                    image.crop(
                        tuple(round(p * n) for p, n in zip(box, image.size * 2, strict=True))
                    )
                )
                / 255.0
            )
            if not rgb.size:
                continue
            red, green, blue = rgb.transpose(2, 0, 1)
            # Require visible red light as well as the learned brightness score;
            # green power is not a fault.
            if np.mean((red > 0.45) & (red - green > 0.20) & (red - blue > 0.05)) < 0.025:
                continue
            try:
                tile = pixel_tile(image, box).float()[None] / 255.0
            except ValueError:
                continue
            with torch.inference_mode():
                if float(lamp(tile).sigmoid()[0]) >= 0.90:
                    found.append((group, box))
        return any(
            ga != gb and vision._nameplate_overlap(a, b)
            for (ga, a), (gb, b) in combinations(found, 2)
        )

    @wraps(extract)
    def read(image, detector, reader, remaining, *args, **kwargs):
        ctx = dict(image=image, decisions=[], tokens=[])
        mark = current.set(ctx)
        try:
            result = extract(image, detector, reader, remaining, *args, **kwargs)
        finally:
            current.reset(mark)
        if not eligible(result, ctx["decisions"]) or (remaining() or 0.0) < 3.0:
            return result
        counts["numeric_lamp_eligible"] += 1
        window = ctx["decisions"][0][0]
        if any(
            t["complete"]
            and t["score"] >= 0.85
            and vision._inside(t["bbox"], window)
            and TEMPERATURE.search(t["text"])
            for t in ctx["tokens"]
        ):
            return result
        if not lamp_boxes(image, window) or (remaining() or 0.0) < 2.0:
            return result
        counts["numeric_lamp_verified"] += 1
        pixels, crop, pad = _display_input(image, window)
        ocr = GlyphOCR(digits, ctx["recognizer"])
        small = ocr.read(pixels)
        native = (
            ocr.read(pixels, original_crop=crop, letterbox=pad)
            if small and (remaining() or 0.0) >= 1.0
            else None
        )
        raw = numeric_agreement(native, small)
        if not raw or not display_code(raw):
            return result
        counts["numeric_lamp_confirmed"] += 1
        return {**result, "display_text": raw, "error_code": display_code(raw), "guidance": None}

    vision.recognize_display = capture
    vision._ocr_tokens = capture_words
    vision.extract_pixels = read
