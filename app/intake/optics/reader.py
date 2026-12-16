import math
import re
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps

from app.intake.photo_vision import photo_observations, unreadable_target
from app.intake.vision_rules import MODEL_LABEL, extract, known_makers, probability
from app.intake.vision_text import (
    NEGATIVE,
    classify,
    extract_with_text,
    model_label_tokens,
    overlap,
    visual_regions,
)

from .learned_display import display_code, load_display_locator, recognize_display

CLASS_ALIASES = {
    "controller": "boiler_controller",
    "nameplate": "boiler_nameplate",
    "LCD display": "display",
}

_NAMEPLATE_PAIR_CLASSES = {"model_caption", "model_value"}


def _inside(inner, outer, *, margin=0.015):
    return all(
        (
            inner[0] >= outer[0] - margin,
            inner[1] >= outer[1] - margin,
            inner[2] <= outer[2] + margin,
            inner[3] <= outer[3] + margin,
        )
    )


@lru_cache(maxsize=2)
def _nameplate_locator(path: Path, expected_class=None):
    from . import load_detector

    if not path.is_file():
        raise RuntimeError("명판 모델명 영역 가중치가 배치되지 않았습니다")
    model = load_detector(path)
    valid = (
        ({"model_value"}, {"boiler_nameplate"}) if expected_class is None else ({expected_class},)
    )
    if expected_class == "model_value" and _paired_nameplate_locator(model):
        valid += (_NAMEPLATE_PAIR_CLASSES,)
    if model.task != "detect" or set(model.names.values()) not in valid:
        raise RuntimeError("명판 가중치의 탐지 클래스가 설정한 역할과 일치하지 않습니다")
    return model


def _paired_nameplate_locator(locator):
    names = getattr(locator, "names", None)
    return (
        isinstance(names, dict)
        and len(names) == 2
        and set(names.values()) == _NAMEPLATE_PAIR_CLASSES
    )


def _same_panel(first, second):
    a, b, c, d = first
    x, y, u, v = second
    shared = max(0.0, min(c, u) - max(a, x)) * max(0.0, min(d, v) - max(b, y))
    # Duplicate proposals cover the same printed panel, not two neighboring stickers.
    return (
        shared >= 0.60 * min((c - a) * (d - b), (u - x) * (v - y))
        and a <= (x + u) / 2 <= c
        and x <= (a + c) / 2 <= u
        and b <= (y + v) / 2 <= d
        and y <= (b + d) / 2 <= v
    )


def _nameplate_pair(rows, size):
    if len(rows) != 2 or {row["class"] for row in rows} != _NAMEPLATE_PAIR_CLASSES:
        return None
    a, b, c, d = caption = next(row["bbox"] for row in rows if row["class"] == "model_caption")
    x, y, u, v = value = next(row["bbox"] for row in rows if row["class"] == "model_value")
    w, h = size
    taller, shorter = max(d - b, v - y) * h, min(d - b, v - y) * h
    # ponytail: pixel-space box geometry handles modest tilt; steep rows need deskew evidence.
    if (
        a + c >= x + u
        or shorter < 0.45 * taller
        or abs(b + d - y - v) * h > 1.5 * taller
        or not -0.25 * shorter <= (x - c) * w <= 5 * taller
    ):
        return None
    return caption, value


def _nameplate_crops(image, roi, row, outline):
    """Keep OCR on the original context pixels and map only token geometry into the line frame."""
    context = image.crop(roi)
    chip = image.crop(row)
    width, height = context.size
    normalized = (
        (row[0] - roi[0]) / width,
        (row[1] - roi[1]) / height,
        (row[2] - roi[0]) / width,
        (row[3] - roi[1]) / height,
    )
    if outline is not None:
        import cv2
        import numpy as np

        quad = np.asarray(outline, dtype=np.float32)
        if quad.shape == (4, 2) and np.isfinite(quad).all():
            tangent = (quad[1] - quad[0] + quad[2] - quad[3]) / 2
            angle = math.degrees(math.atan2(float(tangent[1]), float(tangent[0])))
            if 3 <= abs(angle) <= 26:
                width = round(
                    max(np.linalg.norm(quad[1] - quad[0]), np.linalg.norm(quad[2] - quad[3]))
                )
                height = round(
                    max(np.linalg.norm(quad[3] - quad[0]), np.linalg.norm(quad[2] - quad[1]))
                )
                if 8 <= width <= 2048 and 5 <= height <= 2048:
                    dest = np.float32(
                        [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]]
                    )
                    matrix = cv2.getPerspectiveTransform(quad, dest)
                    chip = ImageOps.expand(
                        Image.fromarray(
                            cv2.warpPerspective(
                                np.asarray(image),
                                matrix,
                                (width, height),
                                borderMode=cv2.BORDER_REPLICATE,
                            )
                        ),
                        border=2,
                        fill="white",
                    )
                    cw, ch = context.size
                    sin, cos = math.sin(math.radians(angle)), math.cos(math.radians(angle))
                    sw, sh = cw * cos + ch * abs(sin), ch * cos + cw * abs(sin)

                    def projected(x, y):
                        dx, dy = x - cw / 2, y - ch / 2
                        return 0.5 + (cos * dx + sin * dy) / sw, 0.5 + (-sin * dx + cos * dy) / sh

                    xs, ys = zip(*(projected(x - roi[0], y - roi[1]) for x, y in quad), strict=True)
                    normalized = (min(xs), min(ys), max(xs), max(ys))

                    def token_geometry(box):
                        x, y, u, v = box
                        cx, cy = projected((x + u) * cw / 2, (y + v) * ch / 2)
                        bw, bh = (u - x) * cw, (v - y) * ch
                        rw, rh = (
                            max(0.65 * bw, (bw - abs(sin) * bh) / cos),
                            max(0.40 * bh, (bh - abs(sin) * bw) / cos),
                        )
                        dx, dy = rw / (2 * sw), rh / (2 * sh)
                        return [
                            max(0.0, cx - dx),
                            max(0.0, cy - dy),
                            min(1.0, cx + dx),
                            min(1.0, cy + dy),
                        ]

                    return context, chip, normalized, token_geometry
    return context, chip, normalized, None


def _nameplate_overlap(first, second):
    a, b, c, d = first
    x, y, u, v = second
    overlap = max(0, min(c, u) - max(a, x)) * max(0, min(d, v) - max(b, y))
    return overlap >= 0.50 * min((c - a) * (d - b), (u - x) * (v - y))


def _same_nameplate_value(tokens, raw, value_box):
    return any(
        raw in token["text"] and _nameplate_overlap(token["bbox"], value_box) for token in tokens
    )


def _verify_merged_row(tokens, caption, value_box, chip, reader, alternate):
    from .families import family_for, normalize, table
    from .value_span import recognize_two_views

    # Accept a caption typo only if the printed suffix agrees with both
    # independent recognizers at native and enlarged size.
    rows = [
        normalize(t["text"])
        for t in tokens
        if t["complete"]
        and t["score"] >= 0.9
        and _nameplate_overlap(t["bbox"], caption)
        and _nameplate_overlap(t["bbox"], value_box)
    ]
    if len(rows) != 1 or not re.match(r"[I|]?모[델멜]명:", rows[0]):
        return None
    primary = recognize_two_views(reader, chip, min_score=0.93)
    if not primary:
        return None
    name = normalize(primary[0])
    printed = rows[0].split(":", 1)[1]
    if not printed.replace("O", "0").endswith(name.replace("O", "0")):
        return None
    families = [r["supported_family"] for r in table()]
    family = family_for(name, families)
    if not family or family_for(printed[: -len(name)] + name, families) != family:
        return None
    other = recognize_two_views(reader, chip, recognizer=alternate)
    makers = known_makers(" ".join(t["text"] for t in tokens))
    if not other or normalize(other[0]) != name or len(makers) > 1:
        return None
    return dict(
        photo_type="NAMEPLATE",
        manufacturer=next(iter(makers), None),
        model=primary[0],
        controller_model=None,
        error_code=None,
        guidance=None,
    )


def _recognize_crops(recognizer, crops):
    # PaddleX changes its shared sampler when batch_size is passed explicitly.
    sampler = getattr(recognizer, "batch_sampler", None)
    previous = sampler.batch_size if sampler is not None else None
    try:
        return list(recognizer(crops, batch_size=1))
    finally:
        if sampler is not None:
            sampler.batch_size = previous


def _corroborates_value_line(image, reader, value):
    """The inner detector already found the line, so do not detect text a second time."""
    import numpy as np

    recognition = getattr(getattr(reader, "paddlex_pipeline", None), "text_rec_model", None)
    if not callable(recognition):
        return False
    results = _recognize_crops(recognition, [np.asarray(image.convert("RGB"))[:, :, ::-1].copy()])
    if len(results) != 1 or not isinstance(results[0].json, dict):
        return False
    data = results[0].json.get("res", results[0].json)
    if not isinstance(data, dict):
        return False
    raw, score = data.get("rec_text"), data.get("rec_score")
    return (
        isinstance(raw, str)
        and raw.isascii()
        and probability(score)
        and score >= 0.85
        and "".join(raw.upper().split()) == "".join(value.upper().split())
    )


def _ocr_tokens(image, reader):
    import numpy as np

    width, height = image.size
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
    return tokens


def _lcd_word(tokens, screen, *, beside_temperature=False):
    # Use the first pass for location only. Its letter guesses are not a correction table.
    inside = [
        row
        for row in tokens
        if row["complete"] and row["score"] >= 0.60 and _inside(row["bbox"], screen)
    ]
    words = [r for r in inside if re.fullmatch(r"[A-Z]{1,2}\d{1,3}E?|\d{2,3}E", r["text"], re.I)]
    if len(words) != 1:
        return None
    box = words[0]["bbox"]
    if beside_temperature:
        temperatures = [
            r["bbox"] for r in inside if re.fullmatch(r"\d{1,2}(?:°?C|℃)", r["text"], re.I)
        ]
        if len(temperatures) != 1 or temperatures[0][0] <= box[2]:
            return None
    return box


def _read_lcd_word(
    image, box, glyph, remaining, *, pattern=r"A\d{1,2}|E\d{2,3}|\d{2,3}E", pads=(0.02, 0.12)
):
    if not box or (remaining() or 0) < 3.0 or not getattr(glyph, "bank_recognizer", None):
        return None
    import numpy as np

    from .lcd_rows import optical_words
    from .partial_lcd import clipped, expand

    first, second = glyph.stock.recognizer, glyph.bank_recognizer
    if first is second:
        return None
    crops = [np.asarray(clipped(image, expand(box, pad))) for pad in pads]
    if min(min(c.shape[:2]) for c in crops) < 6:
        return None
    words = optical_words(first, crops, minimum=0.90)
    if not words[0] or words[0] != words[1] or not re.fullmatch(pattern, words[0]):
        return None
    remaining()
    checks = optical_words(second, crops, minimum=0.90)
    if checks == words:
        return words[0]
    # Some crops close the gap after a separately printed ER marker.
    if words[0].startswith("ER ") and all(
        w in {words[0], words[0].replace(" ", "")} for w in checks
    ):
        return words[0]
    return None


def _room_panel_code(image, tokens, screen, code, glyph, reader, remaining):
    # On two-bank room controls the large right bank can be the setpoint.
    # Never promote it over a smaller reading just because its OCR score wins.
    if not any(t["text"].casefold() == "kotech" and t["score"] >= 0.90 for t in tokens):
        return code
    from .partial_lcd import clipped, expand

    words = [t for t in tokens if t["complete"] and _inside(t["bbox"], screen)]
    numbers = [t for t in words if t["score"] >= 0.6 and re.fullmatch(r"[0-9]{1,3}", t["text"])]
    # If one bank was lost, the remaining bare digits could be a temperature.
    if len(numbers) != 2 or (remaining() or 0) < 6:
        return None
    left, right = sorted(numbers, key=lambda t: t["bbox"][0])
    if (
        left["bbox"][2] >= right["bbox"][0]
        or code not in {right["text"], left["text"]}
        or not {"거실", "난방"}.issubset(t["text"] for t in words if t["score"] >= 0.9)
    ):
        return None
    # Verify the setpoint caption in the higher-resolution screen crop. A
    # second temperature reading is not an error, even if both numbers agree.
    panel = _ocr_tokens(clipped(image, expand(screen, 0.12)), reader)
    if not _separate_setpoint(panel, left["text"], right["text"]):
        return None
    # Keep both OCR crops tight: the adjacent bank begins immediately to the right.
    value = _read_lcd_word(
        image, left["bbox"], glyph, remaining, pattern=r"[0-9]{2,3}", pads=(0, 0.08)
    )
    return value if value == left["text"] else None


def _separate_setpoint(panel, left, right):
    clear = [t for t in panel if t["complete"] and t["score"] >= 0.6]
    if any(re.search(r"실내|현재|온도|℃|°|C$", t["text"]) for t in clear if t["bbox"][0] < 0.4):
        return False
    labels = [t for t in clear if t["score"] >= 0.9 and t["text"] == "설정"]
    values = [t for t in clear if t["score"] >= 0.9 and t["text"] == right]
    if len(labels) != 1 or len(values) != 1 or left == right:
        return False
    a, b, c, d = values[0]["bbox"]
    x, y, u, v = labels[0]["bbox"]
    return (
        a < (x + u) / 2 < c
        and v < (b + d) / 2
        and any(t["text"] == left and t["bbox"][2] < a for t in clear)
        and any(t["text"] in {"C", "°C", "℃"} and t["bbox"][0] >= (a + c) / 2 for t in clear)
    )


def _closeup_row(tokens, screen):
    x, y, u, v = screen
    if (u - x) * (v - y) < 0.60:
        return None
    rows = []
    for token in tokens:
        a, b, c, d = token["bbox"]
        if (
            token["complete"]
            and _inside(token["bbox"], screen)
            and c - a >= (u - x) / 2
            and d - b >= (v - y) / 4
        ):
            rows.append(token["bbox"])
    return rows[0] if len(rows) == 1 else None


class PhotoReader:
    _ocr_tokens = staticmethod(_ocr_tokens)
    _same_panel = staticmethod(_same_panel)
    _inside = staticmethod(_inside)
    _nameplate_pair = staticmethod(_nameplate_pair)
    _nameplate_overlap = staticmethod(_nameplate_overlap)
    _same_nameplate_value = staticmethod(_same_nameplate_value)
    _corroborates_value_line = staticmethod(_corroborates_value_line)
    _recognize_crops = staticmethod(_recognize_crops)
    extract = staticmethod(extract)
    model_label_tokens = staticmethod(model_label_tokens)
    overlap = staticmethod(overlap)
    classify = staticmethod(classify)
    recognize_display = staticmethod(recognize_display)
    extract_with_text = staticmethod(extract_with_text)
    load_display_locator = staticmethod(load_display_locator)
    photo_observations = staticmethod(photo_observations)
    CLASS_ALIASES = CLASS_ALIASES
    MODEL_LABEL = MODEL_LABEL
    NEGATIVE = NEGATIVE

    def _detections(self, output, width, height):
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

        return detections

    def _display_detections(self, image, locator):
        output = locator.predict(
            source=image, conf=0.50, imgsz=384, device="cpu", max_det=2, verbose=False
        )[0]
        return self._detections(output, *image.size)

    def _nameplate_detections(self, image, locator, *, inner_row=False, imgsz=512):
        paired = inner_row and _paired_nameplate_locator(locator)
        output = locator.predict(
            source=image,
            conf=0.50,
            imgsz=imgsz,
            device="cpu",
            max_det=8 if paired else 4,
            verbose=False,
        )[0]
        rows = self._detections(output, *image.size)
        if paired:
            if len(rows) >= 8 or any(row["class"] not in _NAMEPLATE_PAIR_CLASSES for row in rows):
                return []
            unique = []
            for role in ("model_caption", "model_value"):
                matches = sorted((r for r in rows if r["class"] == role), key=lambda r: -r["score"])
                if matches and all(_same_panel(matches[0]["bbox"], r["bbox"]) for r in matches[1:]):
                    matches = matches[:1]
                unique.extend(matches)
            return unique
        merge_class = "model_value" if inner_row else "boiler_nameplate"
        if len(rows) > 1 and all(row["class"] == merge_class for row in rows):
            top, *others = sorted(rows, key=lambda row: row["score"], reverse=True)
            if all(_same_panel(top["bbox"], row["bbox"]) for row in others):
                return [top]
        return rows

    def _bounded_nameplate(
        self,
        image,
        row_box,
        reader,
        known_plate,
        value_reader=None,
        row_outline=None,
        *,
        caption_box=None,
        remaining=None,
    ):
        a, b, c, d = row_box
        w, h = image.size
        dx, dy = c - a, d - b

        def context_roi(above, below):
            roi = (
                max(0, math.floor((a - 1.25 * dx) * w)),
                max(0, math.floor((b - above * dy) * h)),
                min(w, math.ceil((c + 1.60 * dx) * w)),
                min(h, math.ceil((d + below * dy) * h)),
            )
            if caption_box is None:
                return roi
            x, y, u, v = caption_box
            roi = (
                max(0, min(roi[0], math.floor(x * w) - 2)),
                max(0, min(roi[1], math.floor(y * h) - 2)),
                min(w, max(roi[2], math.ceil(u * w) + 2)),
                min(h, max(roi[3], math.ceil(v * h) + 2)),
            )
            # The context budget applies to surrounding text, not a wider-than-usual printed row.
            budget = math.floor(0.35 * h)
            if roi[3] - roi[1] > budget:
                first = max(0, math.floor(min(b, y) * h) - 2)
                last = min(h, math.ceil(max(d, v) * h) + 2)
                top = max(roi[1], last - budget)
                if top > first:
                    return None
                roi = (roi[0], top, roi[2], top + budget)
            return roi

        row = tuple(round(p * n) for p, n in zip(row_box, (w, h, w, h), strict=True))
        roi = context_roi(0.55, 2.8)
        for attempt in range(2):
            if roi is None:
                return None
            crop, value_crop, value_box, project = _nameplate_crops(image, roi, row, row_outline)
            if crop.width < 40 or crop.height < 12 or crop.height > 0.35 * h:
                return None
            tokens = [t for t in self._ocr_tokens(crop, reader) if t["score"] >= 0.85]
            # Measure independent boiler evidence in the unprojected context from this pass.
            _, description, _ = classify([], tokens)
            if (
                description == "UNKNOWN"
                and caption_box is not None
                and row_outline is None
                and getattr(self, "caption_value_reader", None)
            ):
                # The header can omit the maker. Require independent evidence of
                # a gas boiler, not just a string resembling a supported SKU.
                printed = "".join(t["text"].replace(" ", "") for t in tokens if t["complete"])
                if (
                    len(known_makers(printed)) <= 1
                    and "연소기명" in printed
                    and "가스온수보일" in printed
                    and "사용가스명" in printed
                    and "도시가스" in printed
                    and (
                        "급배기방식" in printed
                        or "온수출력" in printed
                        or (
                            re.search(r"난방\W?온수겸용", printed)
                            and re.search(r"[0-9]KW", printed, re.I)
                        )
                    )
                ):
                    description = "NAMEPLATE"
            if (
                attempt
                or description != "UNKNOWN"
                or known_plate
                or caption_box is None
                or remaining is None
            ):
                break
            upper = context_roi(1.0, 2.35)
            # ponytail: one header retry with a fixed reserve; revisit after CPU
            # latency is measured.
            if upper is None or upper[1] >= roi[1] or (remaining() or 0) < 9:
                break
            roi = upper
        if description in {"CONTROLLER", "NOT_BOILER"}:
            return None
        if not known_plate and description != "NAMEPLATE":
            return None
        if caption_box is not None:
            anchors = [t for t in tokens if MODEL_LABEL.search(t["text"])]
            caption = [
                (p * n - o) / s
                for p, n, o, s in zip(
                    caption_box, (w, h, w, h), roi[:2] * 2, crop.size * 2, strict=True
                )
            ]
            alternate = getattr(self, "caption_value_reader", None)
            if (
                alternate
                and not anchors
                and description == "NAMEPLATE"
                and row_outline is None
                and remaining
                and (remaining() or 0) >= 3
            ):
                verified = _verify_merged_row(
                    tokens, caption, value_box, value_crop, reader, alternate
                )
                if verified:
                    return verified
            if (
                len(anchors) != 1
                or not re.search(r"모\s*델\s*명", anchors[0]["text"])
                or not _nameplate_overlap(anchors[0]["bbox"], caption)
            ):
                return None
        if project is not None:
            tokens = [{**t, "bbox": project(t["bbox"])} for t in tokens]
        labels = model_label_tokens(tokens)
        if caption_box is not None:
            # Ignore other printed specifications on a slightly slanted neighboring row.
            labels = [t for t in labels if MODEL_LABEL.search(t["text"]) or overlap(t, value_box)]
        if not labels:
            return None
        result, _ = extract(
            {
                "photo_type": "NAMEPLATE",
                "object_type": "BOILER",
                "regions": [
                    {
                        "id": "learned_model_row",
                        "kind": "nameplate",
                        "bbox": [0, 0, 1, 1],
                        "texts": labels,
                    }
                ],
            }
        )
        if result["model"] and not _same_nameplate_value(labels, result["model"], value_box):
            result["model"] = None
        disagreement = False
        if value_reader is not None and result["model"] and result["model"].isascii():
            # Prove that the verified Korean value token actually covers the selected value crop.
            # Merely finding a different model-label row nearby is not enough to use
            # the Latin reader.
            context_model = result["model"]
            result["model"] = None
            value, score = value_reader(value_crop)
            value = value.strip() if isinstance(value, str) else ""
            if (
                probability(score)
                and score >= 0.85
                and re.fullmatch(
                    r"(?=.*[A-Za-z])(?=.*[0-9])[A-Za-z0-9][A-Za-z0-9 ./_()+-]{1,59}", value
                )
            ):
                # Ignore ASCII case for agreement only; preserve the specialist's printed spelling.
                disagreement = caption_box is not None and value.upper() != context_model.upper()
                if disagreement and _corroborates_value_line(value_crop, reader, value):
                    disagreement = False
                if not disagreement:
                    result["model"] = value
        # Do not substitute the full-frame reader's unconfirmed value for a confirmed
        # OCR disagreement.
        if caption_box is not None and not result["model"] and not disagreement:
            return None
        guidance = None if result["model"] else {"target": "LABEL", "reason": "UNREADABLE"}
        return {**result, "guidance": guidance}

    def _bounded_panel(
        self,
        image,
        box,
        reader,
        *,
        row_locator=None,
        known_plate=False,
        value_reader=None,
        remaining=None,
    ):
        panel = image.crop(tuple(round(p * n) for p, n in zip(box, image.size * 2, strict=True)))
        if panel.width < 40 or panel.height < 32:
            return None
        if row_locator is not None:
            rows = self._nameplate_detections(panel, row_locator, inner_row=True)
            if _paired_nameplate_locator(row_locator):
                pair = _nameplate_pair(rows, panel.size)
                if (
                    len(rows) == 1
                    and rows[0]["class"] == "model_value"
                    and getattr(self, "caption_value_reader", None)
                    and value_reader is None
                    and remaining
                    and remaining() >= 11
                ):
                    # Re-find the missing caption, not a different row. Two OCR
                    # readers must agree on the value independently of the header.
                    from .partial_lcd import clipped
                    from .plate_fields import boiler_context

                    retry = self._nameplate_detections(
                        panel, row_locator, inner_row=True, imgsz=576
                    )
                    match = _nameplate_pair(retry, panel.size)
                    if not match or not _same_panel(rows[0]["bbox"], match[1]):
                        return None
                    caption, value = match
                    bottom = value[3] + 2 * (value[3] - value[1])
                    if not caption[3] <= bottom <= 0.65:
                        return None
                    header = clipped(panel, (0, 0, 1, bottom))
                    header.thumbnail((800, 800))
                    tokens = [
                        t
                        for t in self._ocr_tokens(header, reader)
                        if t["complete"] and t["score"] >= 0.85
                    ]
                    if not boiler_context(self, tokens) or remaining() < 3:
                        return None
                    for token in tokens:
                        x, y, u, v = token["bbox"]
                        token["bbox"] = (x, y * bottom, u, v * bottom)
                    found = _verify_merged_row(
                        tokens,
                        caption,
                        value,
                        clipped(panel, value),
                        reader,
                        self.caption_value_reader,
                    )
                    return found if found and found["manufacturer"] else None
                if pair is None:
                    return None
                caption, value = pair
                return self._bounded_nameplate(
                    panel,
                    value,
                    reader,
                    known_plate,
                    value_reader,
                    caption_box=caption,
                    remaining=remaining,
                )
            if len(rows) != 1 or rows[0]["class"] != "model_value":
                return None
            if value_reader is not None:
                return self._bounded_nameplate(
                    panel, rows[0]["bbox"], reader, known_plate, value_reader=value_reader
                )
            return self._bounded_nameplate(panel, rows[0]["bbox"], reader, known_plate)
        panel.thumbnail((768, 768))
        # A learned rectangle alone is not proof of a boiler or a model-name field.
        result = self.extract_with_text([], self._ocr_tokens(panel, reader))
        return (
            {**result, "guidance": None}
            if result["photo_type"] == "NAMEPLATE" and result["model"]
            else None
        )

    def extract_pixels(
        self,
        image: Image.Image,
        detector,
        reader,
        remaining: Callable[[], float],
        cpu_threads: int,
        learned_display=None,
        learned_locator=None,
        glyph_ocr=None,
        nameplate_locator=None,
        nameplate_inner_locator=None,
        nameplate_value_reader=None,
        *,
        contradicts_fault=None,
    ) -> dict:
        """YOLO 영역과 OCR 상자의 좌표를 같은 사진 위에서 대조한다."""
        import torch

        width, height = image.size
        remaining()
        # 워밍업과 요청 처리는 다른 스레드에서 실행될 수 있다.
        if torch.get_num_threads() != cpu_threads:
            torch.set_num_threads(cpu_threads)
        output = detector.predict(source=image, conf=0.15, imgsz=640, device="cpu", verbose=False)[
            0
        ]
        detections = self._detections(output, width, height)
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

        if (
            nameplate_locator is not None
            and len(plates) <= 1
            and not any(d["class"] == "boiler_controller" for d in objects)
        ):
            remaining()
            rows = self._nameplate_detections(image, nameplate_locator)
            if len(rows) == 1 and rows[0]["class"] in {"model_value", "boiler_nameplate"}:
                label, box = rows[0]["class"], rows[0]["bbox"]
                if not plates or _inside(box, plates[0]["bbox"]):
                    remaining()
                    result = (
                        self._bounded_panel(
                            image,
                            box,
                            reader,
                            row_locator=nameplate_inner_locator,
                            known_plate=bool(plates),
                            value_reader=nameplate_value_reader,
                            remaining=remaining,
                        )
                        if label == "boiler_nameplate"
                        else self._bounded_nameplate(image, box, reader, bool(plates))
                    )
                    remaining()
                    if result is not None:
                        return result

        display_decision = None
        localized = []

        def learned_result(result):
            nonlocal display_decision, localized
            if learned_display is None:
                return result
            result["error_code"] = None
            if result["photo_type"] not in {"BODY", "CONTROLLER"}:
                return result
            if display_decision is None:
                remaining()
                if learned_locator is not None:
                    localized = self._display_detections(image, learned_locator)
                boxes = [
                    d["bbox"]
                    for d in (strong if learned_locator is None else localized)
                    if d["class"] == "display"
                    and d["score"] >= 0.50
                    and (not objects or _inside(d["bbox"], objects[0]["bbox"]))
                ]
                display_decision = ("UNKNOWN", None)
                if len(boxes) == 1:
                    remaining()
                    if glyph_ocr is None:
                        display_decision = self.recognize_display(learned_display, image, boxes[0])
                    else:
                        display_decision = self.recognize_display(
                            learned_display,
                            image,
                            boxes[0],
                            glyph_ocr,
                            retry_word=lambda: _read_lcd_word(
                                image, _lcd_word(tokens, boxes[0]), glyph_ocr, remaining
                            ),
                        )
                    state, text = display_decision
                    if state == "ERROR" and text and text.isdecimal():
                        text = _room_panel_code(
                            image, tokens, boxes[0], text, glyph_ocr, reader, remaining
                        )
                        if not text:
                            result["display_text"] = None
                        display_decision = ("ERROR", text) if text else ("UNKNOWN", None)
                    if (
                        contradicts_fault is not None
                        and state == "ERROR"
                        and text
                        and text.isdecimal()
                        and objects
                        and objects[0]["class"] == "boiler_controller"
                    ):
                        remaining()
                        if contradicts_fault(image, tokens, objects[0]["bbox"]):
                            # Conflicting optical evidence can request another photo,
                            # not prove normality.
                            display_decision = ("UNKNOWN", None)
                            result["display_text"] = None
            state, display_text = display_decision
            if state == "ERROR" and display_text:
                result["display_text"] = display_text
                result["error_code"] = display_code(display_text)
            return result

        def guidance_for(result, observed):
            if display_decision == ("NORMAL", None) and result["photo_type"] == "CONTROLLER":
                return None
            return unreadable_target(image, result, observed + localized, tokens)

        remaining()
        # ponytail: one bounded OCR pass, then match text boxes to YOLO regions.
        # Consider crop re-reading only after the common request deadline is measured on Dev.
        tokens = self._ocr_tokens(image, reader)
        remaining()
        # Never substitute O for 0 by pattern alone. Re-read uncertain NR series
        # print at native resolution and require both readers to agree.
        for token in tokens:
            raw = token["text"]
            if 0.85 <= token["score"] < 0.95 and re.fullmatch(r"NR-[0-9]O[A-Z]", raw):
                checked = _read_lcd_word(
                    image,
                    token["bbox"],
                    glyph_ocr,
                    remaining,
                    pattern=r"NR-[0-9]{2}[A-Z]",
                )
                if checked and checked == raw.replace("O", "0", 1):
                    token["text"] = checked
                else:
                    token["complete"] = False
        if targets:
            # A generic detector hit cannot override explicit appliance wording on that object.
            selected_text = " ".join(
                t["text"]
                for t in tokens
                if t["score"] >= 0.85
                and t["complete"]
                and _inside(t["bbox"], targets[0]["bbox"], margin=0)
            )
            if NEGATIVE.search(selected_text):
                rejected, _ = extract(
                    {"object_type": "OTHER", "photo_type": "NOT_BOILER", "regions": []}
                )
                return {**rejected, "guidance": guidance_for(rejected, detections)}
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
            primary = learned_result(primary)
            if (
                controller
                and primary["error_code"]
                and not all(primary[key] for key in ("manufacturer", "controller_model"))
            ):
                # A display code must not hide separately visible print on the housing.
                housing = self.extract_with_text(detections, tokens, visual_regions(image))
                name = housing["controller_model"]
                if (
                    not primary["controller_model"]
                    and name
                    and any(
                        t["complete"] and t["score"] >= 0.85 and t["text"].strip() == name
                        for t in controller_text
                    )
                ):
                    primary["controller_model"] = name
                maker = housing["manufacturer"]
                if (
                    not primary["manufacturer"]
                    and housing["photo_type"] == "CONTROLLER"
                    and maker
                    and any(
                        t["score"] >= 0.85 and t["complete"] and known_makers(t["text"]) == {maker}
                        for t in controller_text
                    )
                ):
                    primary["manufacturer"] = maker
                    primary["manufacturer_evidence"] = housing["manufacturer_evidence"]
            if any(
                primary[key] for key in ("manufacturer", "model", "controller_model", "error_code")
            ):
                return {**primary, "guidance": guidance_for(primary, detections)}
        visual = visual_regions(image)
        result = learned_result(self.extract_with_text(detections, tokens, visual))
        # Wall controls can show a small fault word alongside a much larger temperature.
        # Only reclassify an unknown scene with explicit heating controls and a unique LCD.
        if (
            not targets
            and result["photo_type"] == "UNKNOWN"
            and learned_locator is not None
            and hasattr(self, "is_fault_word")
            and (remaining() or 0) >= 4
        ):
            controls = {t["text"].strip() for t in tokens if t["complete"] and t["score"] >= 0.90}
            # A close-up can omit the housing. Require an explicit ER marker, not
            # bare digits, on both native OCR reads and on the whole display.
            if (
                "외출" in controls
                and learned_display is not None
                and not NEGATIVE.search(" ".join(controls))
            ):
                screens = self._display_detections(image, learned_locator)
                if (
                    len(screens) == 1
                    and screens[0]["class"] == "display"
                    and screens[0]["score"] >= 0.6
                ):
                    screen = screens[0]["bbox"]
                    word = _read_lcd_word(
                        image,
                        _closeup_row(tokens, screen),
                        glyph_ocr,
                        remaining,
                        pattern=r"ER ?[0-9]{2,3}",
                    )
                    if word:
                        state, detected = self.recognize_display(
                            learned_display, image, screen, glyph_ocr
                        )
                        if (
                            state == "ERROR"
                            and detected
                            and word.replace(" ", "") == detected.replace(" ", "")
                        ):
                            return {
                                **result,
                                "photo_type": "CONTROLLER",
                                "display_text": word,
                                "error_code": display_code(word),
                                "note": None,
                                "guidance": None,
                            }
            if (
                "온도" in controls
                and controls.intersection({"방선택", "난방", "온수"})
                and not NEGATIVE.search(" ".join(controls))
            ):
                screens = self._display_detections(image, learned_locator)
                if (
                    len(screens) == 1
                    and screens[0]["class"] == "display"
                    and screens[0]["score"] >= 0.90
                ):
                    box = _lcd_word(tokens, screens[0]["bbox"], beside_temperature=True)
                    if box and self.is_fault_word(image, box):
                        code = _read_lcd_word(image, box, glyph_ocr, remaining)
                        if code:
                            return {
                                **result,
                                "photo_type": "CONTROLLER",
                                "error_code": code,
                                "display_text": code,
                                "guidance": None,
                            }
        return {**result, "guidance": guidance_for(result, detections + visual)}
