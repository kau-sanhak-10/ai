import json
import re
from collections import Counter
from contextvars import ContextVar

from app.intake.photo_vision import controller_maker
from app.intake.vision_text import CONTROLS, IDENTIFIER, NEGATIVE

GUARDED = {
    "boiler_body",
    "boiler_controller",
    "boiler_nameplate",
    "water_meter",
    "gas_meter",
    "ac_remote",
}


def _small_panel(boxes, inside):
    # A distant wall panel can be mistaken for a remote. Never reframe meters or multiple devices.
    devices = [row for row in boxes if row["class"] in GUARDED and row["score"] >= 0.5]
    if len(devices) != 1 or devices[0]["class"] != "ac_remote" or devices[0]["score"] >= 0.75:
        return None
    box = devices[0]["bbox"]
    if (box[2] - box[0]) * (box[3] - box[1]) > 0.25:
        return None
    screens = [r for r in boxes if r["class"] == "display" and inside(r["bbox"], box)]
    return box if len(screens) == 1 else None


def _inspection_digits(tokens, screen, inside):
    from app.intake.vision_rules import known_makers

    text = " ".join(t["text"] for t in tokens)
    if NEGATIVE.search(text) or known_makers(text) != {"KD_NAVIEN"}:
        return None
    words = [t for t in tokens if inside(t["bbox"], screen, margin=0)]
    # Reject temperatures, competing digits, stray print and partial reads.
    if len(words) != 4 or not all(t["complete"] and t["score"] >= 0.85 for t in words):
        return None
    logo, number, left, right = sorted(words, key=lambda t: t["bbox"][1])
    if (
        known_makers(logo["text"]) != {"KD_NAVIEN"}
        or number["score"] < 0.95
        or not re.fullmatch(r"[0-9]{2,3}", number["text"])
        or {left["text"], right["text"]} != {"운전", "점검"}
        or logo["bbox"][3] >= number["bbox"][1]
        or number["bbox"][3] >= left["bbox"][1]
    ):
        return None
    return number


def _lamp_on(image, labels, number, *, operation=False):
    """Test the appropriate light above an aligned operation/inspection pair."""
    left, right = labels.get("운전"), labels.get("점검")
    if not left or not right:
        return False
    a, b, c, d = right
    h = max(d - b, left[3] - left[1])
    if not (left[2] < a and abs(left[1] - b) < h and b - 6 * h < number[3] < d):
        return False
    if not (left[0] <= (number[0] + number[2]) / 2 <= c):
        return False
    inspection = _lit_color(image, (a, max(0, b - 1.45 * h), c, b))
    if not operation:
        return inspection
    x, y, u, _ = left
    return not inspection and _lit_color(image, (x, max(0, y - 1.45 * h), u, y), green=True)


def _lit_color(image, box, *, green=False, labelled=False, isolated=False):
    patch = image.crop(tuple(round(x * p) for x, p in zip(box, image.size * 2, strict=True)))
    if min(patch.size) < 4:
        return False
    patch.thumbnail((64, 64))
    # A glowing temperature can tint the entire unlabelled inspection zone.
    # Require a bright, localised red light rather than diffuse illumination.
    if isolated:
        low, high = patch.convert("RGB").getextrema()[0]
        if high < 210 or high - low < 80:
            return False
    lit = sum(
        count
        for count, (r, g, blue) in patch.convert("RGB").getcolors(64 * 64)
        if (
            # A saturated yellow core inside a red LED is not a second green lamp.
            (g > 165 and g - blue > 80 and g >= r and not (isolated and r >= 245 and g - r <= 5))
            if green
            # Overexposed temperature digits can cast an orange glow over unlit labels.
            else r > 160
            and ((r - g > 65 and r - blue > 40) if labelled else (r > 2.5 * g and r > 2 * blue))
        )
    )
    return 0.015 <= lit / (patch.width * patch.height) < 0.55


def _retry_screen(panel, rows, maker, labels, glyph, remaining, labels_image):
    from .reader import _read_lcd_word

    def read(box, pattern):
        return _read_lcd_word(panel, box, glyph, remaining, pattern=pattern, pads=(0.04, 0.12))

    candidates = []
    for token in rows:
        a, b, c, d = box = token["bbox"]
        if not token["complete"] or (d - b < 0.13 and token["text"] != "점검"):
            continue
        value = token["text"].upper()
        if re.fullmatch(r"E[0-9RO]\W*[A-Z0-9]{2,3}", value):
            if word := read(box, r"ER ?(?:A\d|\d{2,3})|E\d ?\d{2}"):
                candidates.append(word.replace(" ", "").removeprefix("ER"))
        elif (
            maker == "KD_NAVIEN" and d - b > 0.4 and (c - a) * panel.width < (d - b) * panel.height
        ):
            # A stacked ER + number can be detected as one tall, unreadable word.
            mid = (b + d) / 2
            if read((a, b, c, mid), "ER") and (code := read((a, mid, c, d), r"\d{2,3}")):
                candidates.append(code)
        elif maker == "DAESUNG" and value == "점검" and b > 0.4:
            # A single LCD letter above the inspection caption has no text line of its own.
            h = d - b
            if code := read(
                (max(0, a - (c - a) / 2), max(0, b - 5 * h), min(1, c + (c - a) / 2), b), "A"
            ):
                candidates.append(code)
        elif maker == "KITURAMI" and re.fullmatch(r"\d{2,3}", value):
            warnings = [p for t, p in labels.items() if re.fullmatch("[점첨]검", t)]
            if (
                len(warnings) == 1
                and _lit_color(labels_image, warnings[0])
                and read(box, r"\d{2,3}") == value
            ):
                candidates.append(value)
        elif maker == "KD_NAVIEN" and re.fullmatch(r"\d{2,3}", value):
            panel_labels = {t["text"]: t["bbox"] for t in rows if t["score"] >= 0.85}
            if _lamp_on(panel, panel_labels, box) and read(box, r"\d{2,3}") == value:
                candidates.append(value)
    return candidates[0] if len(candidates) == 1 else None


def _retry_code(image, tokens, glyph, remaining, screen=None):
    """Re-read a unique fault row at native resolution, independently of the full LCD box."""
    from .reader import _read_lcd_word

    labels = {t["text"]: t["bbox"] for t in tokens if t["complete"] and t["score"] >= 0.75}
    text = " ".join(labels)
    models = [
        t["text"]
        for t in tokens
        if t["complete"]
        and t["score"] >= 0.80
        and IDENTIFIER.fullmatch(t["text"].replace(" ", ""))
        and controller_maker(t["text"])
    ]
    if NEGATIVE.search(text) or len(models) != 1 or not any(k in text for k in CONTROLS):
        return None
    maker = controller_maker(models[0])
    rows = [t for t in tokens if t["complete"] and t["score"] >= 0.45]
    marked = [t for t in rows if re.fullmatch(r"E[0-9RO]\W*(?:A?\d{1,3})?", t["text"], re.I)]
    if len(marked) > 1:
        return None

    def read(t, pattern):
        return _read_lcd_word(image, t["bbox"], glyph, remaining, pattern=pattern, pads=(0, 0.07))

    code = None
    if marked:
        token = marked[0]
        word = read(token, r"ER ?(?:A\d{1,2}|\d{2,3})|E\d ?\d{2}|E[R\d]")
        if not word:
            if screen and (remaining() or 0) >= 5 and (crop := screen()):
                code = _retry_screen(*crop, maker, labels, glyph, remaining, image)
                return (code, models[0]) if code else None
            return None
        if len(word) == 2:
            a, b, c, d = token["bbox"]
            adjacent = [
                t
                for t in rows
                if re.fullmatch(r"A?\d{1,3}", t["text"], re.I)
                and (
                    (
                        0 <= t["bbox"][0] - c <= 4 * (c - a)
                        and b < (t["bbox"][1] + t["bbox"][3]) / 2 < d
                    )
                    or (
                        word == "ER"
                        and 0 <= t["bbox"][1] - d < d - b
                        and a < (t["bbox"][0] + t["bbox"][2]) / 2 < c
                    )
                )
            ]
            pattern = r"\d{2}|A\d{1,2}" if word == "ER" else r"\d{2}"
            if len(adjacent) != 1 or not (suffix := read(adjacent[0], pattern)):
                return None
            word += suffix
        code = word.replace(" ", "").removeprefix("ER")
    elif maker == "KD_NAVIEN" and "점검" in labels:
        values = [
            t
            for t in rows
            if re.fullmatch("[0-9I]{2,3}", t["text"]) and _lamp_on(image, labels, t["bbox"])
        ]
        if len(values) == 1:
            code = read(values[0], r"\d{2,3}")
    elif maker == "DAESUNG" and ("물보" in text or "점검" in labels):
        letters = [t for t in rows if re.fullmatch("[AH]", t["text"])]
        if len(letters) == 1:
            code = read(letters[0], "A")
    if not code and screen and (remaining() or 0) >= 5 and (crop := screen()):
        code = _retry_screen(*crop, maker, labels, glyph, remaining, image)
    return (code, models[0]) if code else None


def _small_led_code(image, tokens, boxes, glyph, remaining):
    """Only trust a complete E-prefixed row inside a distant controller candidate."""
    from app.intake.vision_text import bounds

    from .reader import _inside, _read_lcd_word

    if NEGATIVE.search(" ".join(t["text"] for t in tokens)):
        return None
    candidates = []
    for box in boxes:
        if box["class"] != "boiler_controller" or box["score"] < 0.2:
            continue
        a, b, c, d = box["bbox"]
        if (c - a) * (d - b) > 0.1:
            continue
        words = [
            t
            for t in tokens
            if t["complete"] and t["score"] >= 0.6 and _inside(t["bbox"], box["bbox"], margin=0)
        ]
        if len(words) != 2:
            continue
        left, right = sorted(words, key=lambda t: t["bbox"][0])
        if (
            re.fullmatch(r"\D\d", left["text"])
            and re.fullmatch(r"\d{2}", right["text"])
            and left["bbox"][1] < sum(right["bbox"][1::2]) / 2 < left["bbox"][3]
        ):
            candidates.append(bounds([left["bbox"], right["bbox"]]))
    if len(candidates) == 1:
        code = _read_lcd_word(
            image, candidates[0], glyph, remaining, pattern=r"E\d ?\d{2}", pads=(0, 0.07)
        )
        if code:
            return code.replace(" ", ""), None
    return None


def _lit_character(panel, glyph, remaining):
    """An unlit neighbour can look like a repeated letter on red LED displays."""
    import numpy as np

    from .reader import _read_lcd_word

    r, g, b = np.asarray(panel, dtype=np.int16).transpose(2, 0, 1)
    y, x = np.where((r > 160) & (r - g > 60) & (r - b > 40))
    if len(x) < 30:
        return None
    w, h = panel.size
    a, c = int(x.min()), int(x.max()) + 1
    top, bottom = int(y.min()), int(y.max()) + 1
    if not (0.25 < (c - a) / (bottom - top) < 0.9 and bottom - top >= h * 0.16):
        return None
    return _read_lcd_word(
        panel,
        (a / w, top / h, c / w, bottom / h),
        glyph,
        remaining,
        pattern=r"[A-Z]",
        pads=(0.04, 0.10),
    )


def possible(result, strong):
    if result.get("photo_type") not in {"BODY", "CONTROLLER"}:
        return None
    code = result.get("error_code")
    if not isinstance(code, str) or not code.isascii() or not code.isdecimal():
        return None
    objects = [r for r in strong if r["score"] >= 0.50 and r["class"] in GUARDED]
    if len(objects) != 1 or objects[0]["class"] not in {"boiler_body", "boiler_controller"}:
        return None
    return objects[0]


def operating_labels(tokens, display):
    a, b, c, d = display
    center = (a + c) / 2
    normal = [
        ("".join(t["text"].split()), t["bbox"])
        for t in tokens
        if t["complete"] and t["score"] >= 0.85
    ]
    if any(
        "점검" in text and a <= (box[0] + box[2]) / 2 <= c and b <= (box[1] + box[3]) / 2 <= d
        for text, box in normal
    ):
        return None
    if sum(bool(re.fullmatch(r"DR[-–−]?100", text, re.I)) for text, _ in normal) != 1:
        return None
    temps = [
        (text, (x + u) / 2, (y + v) / 2)
        for text, (x, y, u, v) in normal
        if re.fullmatch(r"[가-힣]{0,6}온도", text)
        and a <= (x + u) / 2 <= c
        and b <= (y + v) / 2 <= d
    ]
    left = [text for text, x, _ in temps if x < center]
    right = [text for text, x, _ in temps if x > center]
    lamps = [
        box
        for text, box in normal
        if text == "가동" and center < (box[0] + box[2]) / 2 < c + 0.12 * (c - a) and box[3] < b
    ]
    # Require two physically visible temperature captions, not an inferred value or a
    # spelling substitution.
    if left != ["현재온도"] or len(right) != 1 or right[0] in left or len(lamps) != 1:
        return None
    return lamps[0]


def dual_temperature_layout(tokens, display):
    x_min, t, r, b = display
    center = (x_min + r) / 2
    headings = {"현재온도": [], "희망온도": []}
    for token in tokens:
        if not token["complete"] or token["score"] < 0.85:
            continue
        a, y, c, z = token["bbox"]
        if not (x_min <= a < c <= r and t <= y < z <= b):
            continue
        text = "".join(token["text"].split())
        if re.search(r"점검|오류|고장|(?<![A-Z])ER(?:\d|$)", text, re.I):
            return False
        if text in headings:
            headings[text].append((a, y, c, z))
    if any(len(boxes) != 1 for boxes in headings.values()):
        return False
    left, right = (row[0] for row in headings.values())
    return left[2] < center < right[0] and max(left[1], right[1]) < min(left[3], right[3])


def install_normal_lamps(
    vision,
    artifact,
    body_weights,
    controller_weights,
    display_weights,
    *,
    operation=None,
    dual_temperatures=False,
):
    import torch

    from .device import CLASSES, full, iou, pixels
    from .indicator_geometry import inspect_lamps, load_artifact

    lamp, geo = load_artifact(artifact)
    with body_weights.open("rb") as f:
        body = torch.jit.load(f, map_location="cpu").eval()
    candidate = vision.controller
    actual = {vision.CLASS_ALIASES.get(n, n) for n in candidate.names.values()}
    if candidate.task != "detect" or actual != set(CLASSES):
        raise ValueError("normal lamp reader needs the learned device detector")
    display = vision.load_display_locator(display_weights)
    if operation:
        from .indicator_geometry import pixel_tile, project

        with (operation / "dr100_operation_v98.pt").open("rb") as f:
            operating = torch.jit.load(f, map_location="cpu").eval()
        with torch.inference_mode():
            proof = operating(torch.zeros(1, 3, 24, 40))
        if proof.shape != (1,) or not proof.isfinite().all():
            raise ValueError("operation-lamp checkpoint requires one finite light score")
        geometry = json.loads((operation / "geometry.json").read_text(encoding="utf-8"))
        signatures = [item["signature"] for item in geometry]
        if not 3 <= len(signatures) <= 8 or not all(len(row) == 4 for row in signatures):
            raise ValueError("operation support requires several learned physical lamp locations")
    counts = Counter()
    observed = ContextVar("v97_lamps", default=None)
    old_extract, old_tokens, old_boxes = (
        vision.extract_pixels,
        vision._ocr_tokens,
        vision._detections,
    )

    def tokens(image, reader):
        values = old_tokens(image, reader)
        local = observed.get()
        if local and local["image"] is image:
            local["tokens"] = values
        return values

    def run(image, detector, reader, remaining, *args, reframe=True, **kwargs):
        local = dict(image=image, boxes=[], tokens=[])

        class Detector:
            def predict(self, **query):
                rows = detector.predict(**query)
                if query.get("source") is image:
                    local["boxes"] = old_boxes(rows[0], *image.size)
                return rows

        state = observed.set(local)
        try:
            result = old_extract(image, Detector(), reader, remaining, *args, **kwargs)
        finally:
            observed.reset(state)

        if (
            reframe
            and result["photo_type"] in {"UNKNOWN", "NOT_BOILER"}
            and (remaining() or 0) >= 12
            and (box := _small_panel(local["boxes"], vision._inside))
        ):
            from .partial_lcd import clipped, expand

            # Keep the same 15% context as the LCD reader so bezel print is not cut off.
            chip = clipped(image, expand(box, 0.15))
            candidate_result = run(
                chip, detector, reader, remaining, *args, reframe=False, **kwargs
            )
            if (
                candidate_result["photo_type"] == "CONTROLLER"
                and candidate_result["controller_model"]
                and (
                    candidate_result["manufacturer"]
                    or (
                        candidate_result.get("error_code")
                        and controller_maker(candidate_result["controller_model"])
                    )
                )
                and not candidate_result["model"]
            ):
                return candidate_result
        if operation and dr100_contradiction(result, local, image, remaining):
            return {**result, "error_code": None, "display_text": None}

        def panel_bounds():
            boxes = [
                t["bbox"]
                for t in vision._display_detections(image, display)
                if t["class"] == "display" and t["score"] >= 0.60
            ]
            return boxes[0] if len(boxes) == 1 else None

        def panel_crop():
            from .partial_lcd import clipped

            if box := panel_bounds():
                panel = clipped(image, box)
                if min(panel.size) >= 32:
                    return panel
            return None

        def screen():
            if panel := panel_crop():
                return panel, old_tokens(panel, reader)
            return None

        previous = result.get("error_code") or ""
        if (
            previous.isdecimal()
            and result["photo_type"] == "CONTROLLER"
            and controller_maker(result.get("controller_model")) == "KITURAMI"
            and len(args) >= 4
            and (remaining() or 0) >= 4
        ):
            from .reader import _read_lcd_word

            digits = [
                t
                for t in local["tokens"]
                if t["complete"] and t["score"] >= 0.9 and re.fullmatch(r"\d{2,3}", t["text"])
            ]
            if (
                len(digits) == 1
                and digits[0]["text"] != previous
                and (box := panel_bounds())
                and vision._inside(digits[0]["bbox"], box)
            ):
                # Conflicting code and scene reads need a fresh optical confirmation.
                code = _read_lcd_word(
                    image, digits[0]["bbox"], args[3], remaining, pattern=r"\d{2,3}"
                )
                if code not in (previous, digits[0]["text"]):
                    code = None
                return {**result, "display_text": code, "error_code": code}

        if (
            previous.isdecimal()
            and result["photo_type"] == "CONTROLLER"
            and controller_maker(result.get("controller_model")) == "KD_NAVIEN"
        ):
            labels = {
                t["text"]: t["bbox"] for t in local["tokens"] if t["complete"] and t["score"] >= 0.7
            }
            if previous in labels and _lamp_on(image, labels, labels[previous], operation=True):
                return {**result, "display_text": None, "error_code": None}

        if (
            result["photo_type"] == "CONTROLLER"
            and re.fullmatch(r"([A-Z])\1", previous)
            and len(args) >= 4
            and (remaining() or 0) >= 4
            and any("물보" in t["text"] and t["score"] >= 0.8 for t in local["tokens"])
            and (panel := panel_crop())
            and _lit_character(panel, args[3], remaining) == previous[0]
        ):
            return {**result, "display_text": previous[0], "error_code": previous[0]}

        if (
            result["photo_type"] in {"UNKNOWN", "CONTROLLER"}
            and not result.get("error_code")
            and len(args) >= 4
            and local["tokens"]
            and (remaining() or 0) >= 3.0
            and not any(
                row["class"] in GUARDED - {"boiler_controller"} and row["score"] >= 0.5
                for row in local["boxes"]
            )
            and (
                retry := _retry_code(image, local["tokens"], args[3], remaining, screen)
                or _small_led_code(image, local["tokens"], local["boxes"], args[3], remaining)
            )
        ):
            code, model = retry
            return {
                **result,
                "photo_type": "CONTROLLER",
                "controller_model": result.get("controller_model") or model,
                "display_text": code,
                "error_code": code,
                "guidance": None,
                "note": None,
            }
        if (
            result["photo_type"] == "UNKNOWN"
            and not result.get("error_code")
            and len(args) >= 4
            and {"운전", "점검"}.issubset(t["text"] for t in local["tokens"])
            and not any(r["class"] in GUARDED and r["score"] >= 0.50 for r in local["boxes"])
            and (remaining() or 0) >= 4
        ):
            code = inspection_code(image, local["tokens"], args[1], args[3])
            if code:
                return {
                    **result,
                    "photo_type": "CONTROLLER",
                    "manufacturer": "KD_NAVIEN",
                    "manufacturer_evidence": "CONTROLLER_LOGO",
                    "display_text": code,
                    "error_code": code,
                    "guidance": None,
                    "note": None,
                }
        maybe = possible(result, local["boxes"])
        if not maybe or not local["tokens"] or (remaining() or 0.0) < 1.0:
            return result
        counts["numeric_candidate"] += 1
        box = maybe["bbox"]
        if maybe["class"] == "boiler_body":
            try:
                sample = torch.stack((pixels(image, box), full(image)))[None].float() / 255.0
            except ValueError:
                return result
            with torch.inference_mode():
                p = body(sample).softmax(-1)[0]
            if float(p[CLASSES.index("boiler_controller")]) < 0.90:
                counts["not_a_controller"] += 1
                return result
            row = candidate.predict(
                source=image, conf=0.50, imgsz=384, device="cpu", iou=0.50, verbose=False
            )[0]
            choices = old_boxes(row, *image.size)
            if (
                len(choices) != 1
                or choices[0]["class"] != "boiler_controller"
                or choices[0]["score"] < 0.90
                or iou(box, choices[0]["bbox"]) < 0.75
            ):
                counts["no_corroborated_controller"] += 1
                return result
            box = choices[0]["bbox"]
            counts["body_was_controller"] += 1
        displays = [
            row["bbox"]
            for row in vision._display_detections(image, display)
            if row["class"] == "display" and row["score"] >= 0.50
        ]
        if len(displays) != 1 or not all(
            vision._inside(displays[0], b, margin=0) for b in (box, maybe["bbox"])
        ):
            counts["no_unique_display"] += 1
            return result
        evidence = inspect_lamps(image, local["tokens"], lamp, geo, controller=box)
        counts[evidence["decision"]] += 1
        if evidence["decision"] != "contradiction":
            return result
        # Do not change the type, model or normality; the optical evidence only
        # invalidates this code.
        return {**result, "error_code": None, "display_text": None}

    def inspection_code(image, tokens, state, glyph):
        from .partial_lcd import expand

        screens = vision._display_detections(image, display)
        if len(screens) != 1 or screens[0]["class"] != "display" or screens[0]["score"] < 0.75:
            return None
        region = screens[0]["bbox"]
        number = _inspection_digits(tokens, region, vision._inside)
        if not number or not inspect_lamps(image, tokens, lamp, geo, controller=region).get(
            "saturated_inspection"
        ):
            return None
        box = expand(number["bbox"], 0.15)
        code = number["text"]
        if vision.recognize_display(state, image, box, glyph) == ("ERROR", code):
            return code
        return None

    def dr100_contradiction(result, local, image, remaining):
        # Only corroborate the already selected controller route. No new code or device is emitted.
        code = result.get("error_code")
        if result.get("photo_type") != "CONTROLLER" or not (
            isinstance(code, str) and code.isascii() and code.isdecimal()
        ):
            return False
        raw = [r for r in local["boxes"] if r["class"] in GUARDED and r["score"] >= 0.5]
        if (
            len(raw) > 1
            or any(r["class"] not in {"ac_remote", "boiler_controller"} for r in raw)
            or (remaining() or 0.0) < 1.0
        ):
            return False
        counts["operation_numeric_controller"] += 1
        nested = [
            row["bbox"]
            for row in vision._display_detections(image, display)
            if row["class"] == "display" and row["score"] >= 0.50
        ]
        if len(nested) != 1:
            return False
        (region,) = nested
        label = operating_labels(local["tokens"], region)
        two_temperatures = (
            dual_temperatures
            and len(code) == 4
            and dual_temperature_layout(local["tokens"], region)
        )
        if label is None and not two_temperatures:
            counts["operation_layout_not_seen"] += 1
            return False
        counts["operation_text_seen"] += 1
        detected = candidate.predict(
            source=image, conf=0.50, imgsz=384, device="cpu", iou=0.50, verbose=False
        )[0]
        controllers = old_boxes(detected, *image.size)
        if (
            len(controllers) != 1
            or controllers[0]["class"] != "boiler_controller"
            or controllers[0]["score"] < 0.90
            or not vision._inside(region, controllers[0]["bbox"], margin=0)
        ):
            return False
        if two_temperatures:
            # Do not publish a joined numeric read when both captioned temperature
            # slots are visible.
            counts["dual_temperature_contradiction"] += 1
            return True
        found = []
        for signature in signatures:
            physical = project(region, signature)
            if not vision._inside(physical, controllers[0]["bbox"], margin=0):
                continue
            if physical[3] >= label[3] or not max(physical[0], label[0]) < min(
                physical[2], label[2]
            ):
                continue
            try:
                found.append((physical, pixel_tile(image, physical)))
            except ValueError:
                continue
        if len(found) < 2:
            counts["operation_no_light_neighborhood"] += 1
            return False
        with torch.inference_mode():
            scores = (
                operating(torch.stack([p for _, p in found]).float() / 255.0).sigmoid().tolist()
            )
        positives = [box for (box, _), p in zip(found, scores, strict=True) if 0.90 <= p <= 1.0]
        verified = len(positives) >= 2 and all(
            vision._nameplate_overlap(positives[0], b) for b in positives[1:]
        )
        counts["operation_contradiction" if verified else "operation_light_not_confirmed"] += 1
        return verified

    vision.extract_pixels = run
    vision._ocr_tokens = tokens
    return counts
