"""Optional fault-row reader. The existing boiler and nameplate models remain authoritative."""

import hashlib
import re
from collections import defaultdict

ASSETS = {
    "best.pt": "0e97cb032846c285e0269c92ce87fd66e25d797c292776ed4c93ab9aa298c86c",
    "lcd_ocr/inference.json": "fdba3331cd2342a108fb906f5005ca6d2243be8ba6141f1261a400f4aff62def",
    "lcd_ocr/inference.pdiparams": (
        "e6234bd327d91a86e338ff206e8667b33bbabacdf6638e0ff4755608dada1d4d"
    ),
    "lcd_ocr/inference.yml": "27e91d0582f40168aa218303c76e184bc78fa7a5d105aad0cfbad8458b441067",
}


def verify_lcd(root):
    for name, expected in ASSETS.items():
        with (root / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"LCD 모델 파일 불일치: {name}")


def unsafe_fallback(code, marker):
    # Filter after selection. Rejecting an OCR beam early can simply promote
    # the next misread of two adjacent numbers (06 + 22°C -> 0622 or 0E22).
    if code[:1].isdigit():
        return not (
            re.fullmatch("[0-9]{2,3}E", code)
            or (re.fullmatch("[0-9]{1,3}", code) and marker.startswith("ER"))
        )
    return bool(re.fullmatch("E[0-9]", code))


def same_row(a, b):
    x, y, u, v = a
    left, t, r, d = b
    return (
        u <= left
        and abs(y + v - t - d) < 0.95 * min(v - y, d - t)
        and left - u < 4 * max(u - x, r - left)
        and 0.5 * (v - y) < d - t < 2 * (v - y)
    )


def decide(reads):
    """Require agreement across detector resolutions, not just overlapping crops."""
    hits = defaultdict(set)
    sides = []
    for scale, boxes in reads.items():
        for b in boxes:
            scores = defaultdict(list)
            for text, score in b["ocr"]:
                token = "".join(text.upper().split())
                if score >= 0.90 and re.fullmatch(
                    r"(?:ER)?(?:E[0-9]{1,3}|A[A-Z0-9]?|[0-9]{2,3}E?)", token
                ):
                    scores[token].append(score)
            for word, conf in scores.items():
                if len(conf) < 2 or max(conf) < 0.96:
                    continue
                if b["p"] >= 0.08 and min(conf) >= 0.95 and len(conf) == 3:
                    sides.append((scale, word, b["box"]))
                if b["p"] >= 0.14 and not re.fullmatch("E[0-9]|[0-9]{3}", word):
                    hits[word].add(scale)
    # Repeated digits can collapse during whole-row OCR. Require both separated
    # banks and a matching three-digit observation at a different resolution.
    joined = set()
    for _, left, a in sides:
        if re.fullmatch("E[0-9]", left):
            for scale, right, b in sides:
                if re.fullmatch("[0-9]{2}", right) and same_row(a, b):
                    hits[left + right].add(scale)
                    if any(
                        other != scale
                        and any(
                            item["p"] >= 0.5
                            and item["box"][0] < b[0]
                            and item["box"][2] >= b[2] - 0.02
                            and a[1] < sum(item["box"][1::2]) / 2 < a[3]
                            and sum(s == left[1] + right and v >= 0.95 for s, v in item["ocr"]) >= 2
                            for item in group
                        )
                        for other, group in reads.items()
                    ):
                        joined.add(left + right)
    strong = {word for word, scales in hits.items() if len(scales) >= 2}
    explicit = {
        word for word in strong if word.startswith("E") or re.fullmatch("[0-9]{2,3}E", word)
    }
    if len(joined) == 1 and all(re.fullmatch("E[0-9]{2}", w) for w in explicit):
        full = next(iter(joined))
        if explicit == {full[:2] + full[-1]} and full[1] == full[2]:
            return full
    options = explicit or {w for w in strong if w.startswith("A")} or strong
    return next(iter(options)) if len(options) == 1 else ""


def _lit_segments(crop, *, red):
    """Separate dim reflective LCD strokes from the background, or isolate lit segments."""
    import cv2

    blue, green, r = cv2.split(crop)
    if red:
        channel = cv2.subtract(r, cv2.max(blue, green))
        if channel.max() < 60 or (channel > 45).mean() < 0.05:
            return None
    elif (blue < 90).mean() > 0.95:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        dark = cv2.subtract(cv2.GaussianBlur(gray, (0, 0), max(1, gray.shape[0] / 10)), gray)
        if dark.max() < 8:
            return None
        return cv2.cvtColor(cv2.normalize(dark, None, 0, 255, cv2.NORM_MINMAX), cv2.COLOR_GRAY2BGR)
    else:
        if blue.max() < 175 or (blue < 90).mean() < 0.55:
            return None
        channel = blue
    _, mask = cv2.threshold(channel, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if not 0.05 < (mask > 0).mean() < 0.4:
        return None
    return cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR)


def _retry_segments(row, crops, ocr):
    words = {s for s, _ in row["ocr"]}
    red = any(re.fullmatch("0[0-9]", s) for s in words)
    if not red and not (len(words) > 1 and all(s.startswith("A") for s in words)):
        return
    lit = [_lit_segments(c, red=red) for c in crops]
    if any(c is None for c in lit):
        return
    alt = [r.json["res"] for r in ocr.predict(input=lit, batch_size=3)]
    values = [(r["rec_text"], r["rec_score"]) for r in alt]
    if len(values) != 3 or not all(s == values[0][0] and p >= 0.95 for s, p in values):
        return
    if (
        re.fullmatch("0[0-9]", values[0][0])
        if red
        else values[0][0] in words and len(values[0][0]) > 1
    ):
        row["ocr"] = values


def _check_tail(word, reads, frame, ocr, remaining, fit_glyph):
    """A slim last 1 can be lost on tight crops. Recheck width, not height."""
    if not re.fullmatch(r"E[0-9]{2}", word):
        return word
    rows = [
        group[0]
        for group in reads.values()
        if group
        and group[0]["p"] >= 0.14
        and any(s == word and p >= 0.9 for s, p in group[0]["ocr"])
    ]
    if len(rows) < 2 or remaining() < 2:
        return ""
    longer = sum(any(s == word + "1" and p >= 0.85 for s, p in r["ocr"]) for r in rows)
    h, w = frame.shape[:2]
    # When the tight crops never see a tail, check both wider margins
    # across every scale. Never extend a code from just one wider view.
    extra = longer < 2 and len(rows) >= 4
    crops = []
    for row in rows if extra else rows[:2]:
        x, y, u, v = row["box"]
        a, b = u - x, v - y
        pads = (0.28, 0.36) if extra else (0.20, 0.28)
        if u + pads[-1] * a >= 1:
            return ""
        for pad in pads:
            crop = frame[
                max(0, round(h * (y - 0.06 * b))) : round(h * (v + 0.06 * b)),
                max(0, round(w * (x - 0.06 * a))) : round(w * (u + pad * a)),
            ]
            crops.append(fit_glyph(crop))
    retry = [r.json["res"] for r in ocr.predict(input=crops, batch_size=4)]
    if len(retry) != len(crops):
        return ""
    if (longer >= 2 or extra) and all(
        r["rec_text"] == word + "1" and r["rec_score"] >= 0.9 for r in retry
    ):
        return retry[0]["rec_text"]
    if longer < 2 and all(r["rec_text"] == word and r["rec_score"] >= 0.9 for r in retry):
        return word
    return ""


def load_lcd(root):
    from paddleocr import TextRecognition

    from . import load_detector
    from .glyph_ocr import fit_glyph

    verify_lcd(root)
    detector = load_detector(root / "best.pt")
    ocr = TextRecognition(
        model_name="en_PP-OCRv5_mobile_rec",
        model_dir=str(root / "lcd_ocr"),
        device="cpu",
        cpu_threads=1,
        enable_mkldnn=True,
    )

    def read(image, remaining):
        import numpy as np

        frame = np.asarray(image)[:, :, ::-1].copy()
        h, w = frame.shape[:2]
        reads = {}
        for size in (352, 448, 544, 640, 768):
            if remaining() < 2.5:
                break
            out = detector.predict(
                frame, imgsz=size, conf=0.08, verbose=False, iou=0.4, max_det=2, device="cpu"
            )[0]
            rows = reads[size] = []
            crops = []
            for (x, y, u, v), score in zip(
                out.boxes.xyxy.tolist(), out.boxes.conf.tolist(), strict=True
            ):
                a, b = u - x, v - y
                if min(a, b) < 8:
                    continue
                rows.append(dict(p=score, box=(x / w, y / h, u / w, v / h), ocr=[]))
                for margin in (0.05, 0.14, 0.24):
                    crop = frame[
                        max(0, round(y - b * margin)) : round(v + b * margin),
                        max(0, round(x - a * margin)) : round(u + a * margin),
                    ]
                    crops.append(fit_glyph(crop))
            if crops and remaining() > 1.5:
                for i, result in enumerate(ocr.predict(input=crops, batch_size=6)):
                    values = result.json
                    rec = values.get("res", values)
                    rows[i // 3]["ocr"].append((rec["rec_text"], rec["rec_score"]))
                if rows[0]["p"] >= 0.6 and remaining() > 3:
                    _retry_segments(rows[0], crops[:3], ocr)
            if size == 448 and not any(reads.values()):
                break
            if word := decide(reads):
                if (word.startswith("E") and not re.fullmatch("E[0-9]{2}", word)) or (
                    word.startswith("A") and size >= 544
                ):
                    break
                if word.isdigit() and word.startswith("0") and size >= 544:
                    # A faint Er above the digits may first appear at 544.
                    if size == 544 and any(
                        s.upper() == "ER" and p >= 0.95 for b in rows for s, p in b["ocr"]
                    ):
                        continue
                    break
                if (
                    word.isdigit()
                    and size >= 544
                    and not any(
                        b["p"] < 0.5 or any(t.upper().startswith("E") for t, _ in b["ocr"])
                        for group in reads.values()
                        for b in group
                    )
                ):
                    break
        return _check_tail(decide(reads), reads, frame, ocr, remaining, fit_glyph), reads

    return read


def _repeated_a_code(reads):
    # A thin digit can disappear on a single crop. Require one clear row,
    # a second agreeing pair and support at a third detector resolution.
    votes = defaultdict(dict)
    for scale, group in reads.items():
        if sum(row["p"] >= 0.5 for row in group) > 1:
            return ""
        for row in group:
            if row["p"] < 0.5:
                continue
            for token, score in row["ocr"]:
                if score >= 0.9 and token != "A" and not re.fullmatch("A[0-9]", token):
                    return ""
                if score >= 0.9 and re.fullmatch("A[0-9]", token):
                    votes[token].setdefault(scale, []).append(score)
    if len(votes) == 1:
        code, by_scale = next(iter(votes.items()))
        counts = sorted(map(len, by_scale.values()), reverse=True)
        if (
            len(counts) >= 3
            and counts[0] == 3
            and counts[1] >= 2
            and max(max(v) for v in by_scale.values()) >= 0.96
        ):
            return code
    return ""


def _narrow_end(reads):
    # A thin final digit may be just outside the tighter detection. Never
    # infer it from a prefix: require two full row reads and scene OCR below.
    candidates = defaultdict(set)
    for scale, boxes in reads.items():
        for b in boxes:
            for token, confidence in b["ocr"]:
                if b["p"] >= 0.1 and confidence >= 0.9 and re.fullmatch("E[0-9]{2,3}", token):
                    candidates[token].add(scale)
    if len(candidates) == 1:
        word, seen = next(iter(candidates.items()))
        if len(seen) >= 2 and any(
            sum(s == word and p >= 0.96 for s, p in b["ocr"]) >= 2
            for group in reads.values()
            for b in group
            if b["p"] >= 0.1
        ):
            return word
    return ""


def _inspection(image, tokens, reads, word, panel=None):
    from .left_lamp import TEMPERATURE
    from .normal_lamps import _lamp_on, _lit_color

    labels = {t["text"]: t["bbox"] for t in tokens if t["score"] >= 0.8 and t["complete"]}
    blocks = [b for boxes in reads.values() for b in boxes]
    digits = [b["box"] for b in blocks if sum(s == word and c >= 0.9 for s, c in b["ocr"]) >= 2]
    if (
        len(digits) < 2
        or not any(
            all(s == word and score >= 0.94 for s, score in b["ocr"]) and len(b["ocr"]) == 3
            for b in blocks
        )
        or any(
            score >= 0.9 and re.fullmatch(r"[0-9]{2,}", s) and s != word
            for b in blocks
            for s, score in b["ocr"]
        )
    ):
        return False
    if "운전" in labels and "점검" not in labels:
        for token in tokens:
            if token["text"] == "점검" and token["complete"] and token["score"] >= 0.7:
                labels["점검"] = token["bbox"]
    # Separate inspection and combustion lights beneath a red numeric display.
    strip = {s.replace(" ", "").strip("-"): box for s, box in labels.items()}
    # The NR tag sits above and to the left of the digits. A damaged tag
    # requires corroborating controls; never rewrite the published model.
    x, y, u, v = digits[0]
    tagged = any(
        right <= x
        and bottom <= y
        and (
            re.fullmatch(r"NR-[12]0E", tag.upper())
            or (
                re.fullmatch(r"NR-[12I][0ODQ]E", tag.upper())
                and (
                    {"난방조절", "온수조절"} & strip.keys()
                    or (
                        any(s.endswith("수조절") for s in strip)
                        and any(
                            "나비엔" in t["text"] and t["score"] >= 0.7 and t["complete"]
                            for t in tokens
                        )
                    )
                )
            )
        )
        for tag, (_, _, right, bottom) in strip.items()
    )
    # Printed inspection/combustion labels override the unlabelled layout:
    # these panels have the fault lamp on the left, not the right.
    labelled = {"점검", "연소"} <= strip.keys()
    if not labelled and (
        tagged or (panel and len(digits) >= 3 and _vertical_display(image, digits[0], panel))
    ):
        if word == "00" or len(word) != 2 or any(TEMPERATURE.search(t) for t in labels):
            return False
        mid = (x + u) / 2
        top, bottom = v + 0.25 * (v - y), v + 0.85 * (v - y)
        left, right = (x, top, mid, bottom), (mid, top, u, bottom)
        return (
            bottom <= 1
            and _lit_color(image, right, labelled=True, isolated=True)
            and not _lit_color(image, left, green=True)
            and not _lit_color(image, right, green=True, isolated=True)
        )
    if (
        labelled
        and any(re.fullmatch(r"NR-\d+[A-Z]+", s.upper()) for s in labels)
        and not any(TEMPERATURE.search(t) for t in labels)
        and word != "00"
    ):
        _, t, left, d = strip["점검"]
        right, top, _, _ = strip["연소"]
        mid = (left + right) / 2
        if (
            x < mid < u
            and 0 < t - v < v - y
            and abs(top - t) < d - t
            and left < right
            and _lit_color(image, (left, t, mid, d), labelled=True)
            and not _lit_color(image, (mid, t, right, d), labelled=True)
            and not _lit_color(image, (mid, t, right, d), green=True)
        ):
            return True
    if labelled:
        return False
    # Horizontal inspection/operation bar under a Navien LCD. A bare
    # number, a printed service number, or a green operation light is not an error.
    if (
        "운전" in labels
        and "난방" in labels
        and any("온수" in t for t in labels)
        and any(re.fullmatch(r"(?:(?:경동?)?나비엔(?:ON)?|NAVIEN)", t.upper()) for t in labels)
        and not any(TEMPERATURE.search(t) for t in labels)
        and word != "00"
    ):
        a, t, _, d = labels["운전"]
        if u < a < u + 2 * (u - x) and 0 < t - v < 2 * (v - y):
            bar = (x, t - (d - t) / 2, u, min(1, d + (d - t) / 2))
            if (
                _lit_color(image, bar, labelled=True)
                and not _lit_color(image, bar, green=True)
                and not _lit_color(image, (x, y, u, v), labelled=True)
            ):
                return True
    if "점검" in labels and _lit_color(
        image, labels["점검"], labelled="운전" in labels and word.startswith("0")
    ):
        return True
    if "확인" in labels:
        a, t, r, d = labels["확인"]
        paired = "운전" in labels and word.startswith("0")
        if _lit_color(
            image,
            (a, max(0, t - 1.5 * (d - t)), r, t + 0.15 * (d - t) if paired else t),
            labelled=paired,
        ):
            return True
    for x, y, u, v in digits:
        if (
            word.startswith("0")
            and word != "00"
            and _lit_color(
                image,
                (
                    max(0, x - 0.25 * (u - x)),
                    v,
                    min(1, u + 0.75 * (u - x)),
                    min(1, v + 1.5 * (v - y)),
                ),
            )
        ):
            return True
        if _lamp_on(image, labels, (x, y, u, v)):
            return True
        for b in blocks:
            a, t, r, d = b["box"]
            if (
                0 <= y - d < v - y
                and a < (x + u) / 2 < r
                and sum(s.upper() == "ER" and c >= 0.55 for s, c in b["ocr"]) >= 2
            ):
                return True
    return False


def _vertical_display(image, row, panel):
    """Check a dark vertical display between two light side panels, not a bare LED."""
    from PIL import ImageStat

    x, y, u, v = row
    a, b, c, d = panel
    w, h = u - x, v - y
    if not (
        min(w * image.width, h * image.height) >= 8
        and a <= x - 2 * w
        and u + 2 * w <= c
        and b <= y - 0.5 * h
        and v + 2 * h <= d
        and 0.35 <= ((x + u) / 2 - a) / (c - a) <= 0.65
    ):
        return False

    def brightness(left, top, right, bottom):
        area = image.crop(
            (
                round(left * image.width),
                round(top * image.height),
                round(right * image.width),
                round(bottom * image.height),
            )
        )
        return ImageStat.Stat(area.convert("L")).median[0]

    dark = max(
        brightness(x - 0.3 * w, y, x, v),
        brightness(u, y, u + 0.4 * w, v),
        brightness(x, y - 0.5 * h, u, y),
    )
    light = min(brightness(x - 2 * w, y, x - w, v), brightness(u + w, y, u + 2 * w, v))
    if light - dark < 50:
        return False
    # The strokes of a 1 or 7 can occupy far less than half of the row.
    row_image = image.crop(
        (
            round(x * image.width),
            round(y * image.height),
            round(u * image.width),
            round(v * image.height),
        )
    )
    bright = sum(row_image.convert("L").histogram()[dark + 60 :])
    return 0.05 <= bright / (row_image.width * row_image.height) < 0.75


def compensate_dim(image):
    # ponytail: global underexposure only; do not boost black frames or change
    # white balance. Local shadows and highlights need separate calibration.
    hist = image.convert("L").histogram()
    limit = image.width * image.height / 100
    total = 0
    for level in range(255, -1, -1):
        total += hist[level]
        if total >= limit:
            break
    if not 45 <= level < 120:
        return image
    gain = min(2.5, 225 / level)
    return image.point([min(255, round(i * gain)) for i in range(256)] * 3)


def _blurry(image):
    import cv2
    import numpy as np

    small = image.copy()
    small.thumbnail((768, 768))
    gray = cv2.cvtColor(np.asarray(small), cv2.COLOR_RGB2GRAY)
    # ponytail: screen for severe whole-frame blur; local glare still needs field data.
    return cv2.Laplacian(gray, cv2.CV_32F).var() < 5


# Only exact printed IDs from the team's 15 boiler families qualify on retry.
PANEL_IDS = frozenset(
    [
        "NCTR-70",
        "CTR-5700PLUS",
        "NCTR-7700",
        "DR-240N",
        "DCR-11",
        "DR-100",
        "DCR-21B",
        "DSR-225E",
        "NR-40S",
        "NR-63S",
        "NR-60D",
        "NR-25S",
        "NR-40E",
    ]
)


def _printed_model(vision, image, reader, box, maker):
    from PIL import Image

    from app.intake.photo_vision import controller_maker
    from app.intake.vision_rules import known_makers

    from .families import normalize
    from .partial_lcd import clipped, expand
    from .value_span import recognize_two_views

    # A tight enclosure can cut off the model beside the logo.
    panel = clipped(image, expand(box, 0.05))
    w, h = panel.size
    scale = min(3, 800 / max(w, h))
    panel = panel.resize((round(w * scale), round(h * scale)), Image.Resampling.BICUBIC)
    tokens = [t for t in vision._ocr_tokens(panel, reader) if t["complete"] and t["score"] >= 0.85]
    ids = [t for t in tokens if controller_maker(normalize(t["text"]))]
    if len(ids) != 1 or ids[0]["score"] < 0.96:
        return None
    label = ids[0]
    model = normalize(label["text"])
    if model not in PANEL_IDS:
        return None
    logos = known_makers(" ".join(t["text"] for t in tokens))
    if maker:
        logos.add(maker)
    if logos != {controller_maker(model)}:
        return None
    check = recognize_two_views(reader, clipped(panel, label["bbox"]), min_score=0.96)
    return model if check and normalize(check[0]) == model else None


def read_panel(vision, image, reader, remaining, lcd, display=None, *, original=None):
    from app.intake.photo_vision import _inside, controller_maker
    from app.intake.vision_rules import known_makers
    from app.intake.vision_text import CONTROLS, IDENTIFIER, NEGATIVE, PLATE_WORDS

    from .left_lamp import TEMPERATURE
    from .partial_lcd import clipped as crop
    from .partial_lcd import expand, native, overlap

    word, reads = lcd(image, remaining)
    blocks = [b for boxes in reads.values() for b in boxes]
    if not blocks or remaining() < 3:
        return None
    blurred = _blurry(image)
    # A cropped row may consistently read a shorter but valid code.
    main = max(blocks, key=lambda b: b["p"])["box"]
    clipped = min(main[:2]) < 0.01 or max(main[2:]) > 0.99
    # A failed wide-row recheck must not fall through to a shorter code.
    if not word and re.fullmatch(r"E[0-9]{2}", decide(reads)):
        return dict(
            photo_type="CONTROLLER",
            manufacturer=None,
            controller_model=None,
            model=None,
            error_code=None,
            guidance={"target": "DISPLAY", "reason": "UNREADABLE"},
        )
    uncertain = (
        clipped
        or not word
        and any(
            b["p"] >= 0.6 and any(re.fullmatch(r"(?:A.|0[0-9]|E[0-9])", s) for s, _ in b["ocr"])
            for b in blocks
        )
    )
    narrow = not word and _narrow_end(reads)
    # Keep an incomplete read only as a candidate for an independent panel
    # check. A faint last digit can drop out of an otherwise clear Er row.
    partial = set()
    if not (word or narrow or clipped or blurred) and remaining() >= 7:
        partial = {
            s.upper()
            for b in blocks
            for s, p in b["ocr"]
            if p >= 0.95 and re.fullmatch(r"(?:ER[0-9]{2}|E[0-9]{3})", s.upper())
        }
    if not word and not narrow and not uncertain and not blurred and len(partial) != 1:
        return None

    def devices(scene, size=384):
        out = vision.controller.predict(
            source=scene, imgsz=size, device="cpu", conf=0.70, iou=0.35, verbose=False
        )[0]
        return vision._detections(out, *scene.size)

    boxes = devices(image)
    # A small close-up can put the enclosure right against the frame. Pad
    # only the detector input; all text and codes come from the original.
    if (
        not (boxes or blurred or clipped)
        and max(image.size) <= 480
        and re.fullmatch("ER[0-9]{2}", word)
        and sum(b["p"] >= 0.75 for b in blocks) >= 2
        and remaining() >= 4
    ):
        from PIL import ImageOps

        pad = round(max(image.size) / 10)
        border = devices(ImageOps.expand(image, pad, (127, 127, 127)))
        if len(border) == 1 and border[0]["class"] == "boiler_controller":
            bbox = tuple(
                min(1, max(0, (x * (n + 2 * pad) - pad) / n))
                for x, n in zip(border[0]["bbox"], image.size * 2, strict=True)
            )
            boxes = [dict(border[0], bbox=bbox)]
    if (
        not boxes
        and not (blurred or clipped)
        and re.fullmatch(r"[0-9]{2}", word)
        and _vertical_display(image, main, (0, 0, 1, 1))
        and remaining() >= 4
    ):
        boxes = devices(image, 544)
    # Retry the enclosure only. The code and all printed text still need
    # independent evidence on the original, uncorrected frame.
    if (
        not boxes
        and not (blurred or clipped)
        and re.fullmatch(r"E[0-9]{3}", word)
        and max(b["p"] for b in blocks) >= 0.70
        and remaining() >= 4
    ):
        if main[2] - main[0] < 0.12 and max(image.size) >= 640:
            boxes = devices(image, 768)
        elif sum(image.convert("L").histogram()[245:]) > image.width * image.height / 2:
            boxes = devices(image.point([max(0, round(i * 0.8) - 30) for i in range(256)] * 3))
    # A wall switch beside the panel can be classified as a boiler body.
    # Never discard an overlapping device or a competing controller.
    if (
        len(boxes) == 2
        and {b["class"] for b in boxes} == {"boiler_controller", "boiler_body"}
        and re.fullmatch(r"E(?:R[0-9]{2}|[0-9]{3})", word)
        and not (blurred or clipped)
        and remaining() >= 5
    ):
        panel = next(b for b in boxes if b["class"] == "boiler_controller")
        if (
            not overlap(boxes[0]["bbox"], boxes[1]["bbox"])
            and all(_inside(b["box"], panel["bbox"]) for b in blocks)
            and lcd(crop(image, panel["bbox"]), remaining)[0] == word
        ):
            boxes = [panel]
    # An adjacent wall switch can also score as a panel. Only use the device
    # containing the row, and reject competing rows on separate devices.
    single = len(boxes) == 1 and boxes[0]["class"] == "boiler_controller"
    mixed = any(b["class"] != "boiler_controller" for b in boxes)
    appliance = (
        len(boxes) == 1
        and boxes[0]["class"] == "hvac"
        and not (blurred or clipped)
        and bool(word)
        and _repeated_a_code(reads) == word
        and all(s == word and p >= 0.95 for b in blocks if b["p"] >= 0.5 for s, p in b["ocr"])
    )
    if mixed and not appliance:
        # A single enclosure may receive two class labels. Require a boiler
        # brand and panel controls below; never relax the two-device veto.
        if (
            len(boxes) != 2
            or {b["class"] for b in boxes} != {"hvac", "boiler_controller"}
            or not re.fullmatch("A[A-Z0-9]", word)
        ):
            return None
        from .device import iou

        if iou(boxes[0]["bbox"], boxes[1]["bbox"]) < 0.8:
            return None
        boxes = [b for b in boxes if b["class"] == "boiler_controller"]
    if boxes:
        boxes = [b for b in boxes if _inside(main, b["bbox"])]
        if not boxes or any(
            b["p"] >= 0.5 and not _inside(b["box"], boxes[0]["bbox"]) for b in blocks
        ):
            return None
    # Dim split displays may show only the right temperature-sized number.
    # Accept a prefix only if two panel crops see it in the same physical LCD.
    split = original is not None and original is not image and re.fullmatch("[1-9][0-9]", word)
    if (
        single
        and boxes[0]["score"] >= 0.9
        and not (clipped or blurred)
        and (len(partial) == 1 or split)
        and remaining() >= 7
    ):
        candidate = next(iter(partial), "")
        if candidate.startswith("ER"):
            consistent = (
                sum(
                    any(s.upper() == candidate and p >= 0.95 for b in rows for s, p in b["ocr"])
                    for rows in reads.values()
                )
                >= 2
            )
            if consistent and all(
                remaining() >= 4
                and lcd(crop(image, expand(boxes[0]["bbox"], m)), remaining)[0] == candidate
                for m in (0, 0.05)
            ):
                word, uncertain = candidate, False
        elif display is not None:
            screens = vision._display_detections(image, display)
            if (
                len(screens) == 1
                and screens[0]["class"] == "display"
                and screens[0]["score"] >= 0.80
                and _inside(main, screens[0]["bbox"])
            ):
                screen = screens[0]["bbox"]
                for margin in (0, 0.2) if split else (0.1,):
                    if remaining() < 4:
                        break
                    view = expand(boxes[0]["bbox"], margin)
                    value, seen = lcd(crop(image, view), remaining)
                    if (
                        not re.fullmatch("E[0-9]{3}", value)
                        or not value.endswith(word)
                        or (candidate and value != candidate)
                        or not all(
                            _inside(native(b["box"], view), screen)
                            for group in seen.values()
                            for b in group
                        )
                    ):
                        break
                    candidate = value
                else:
                    word, uncertain, main = candidate, False, screen
    if not (word or narrow or uncertain or blurred):
        return None
    remaining()
    scene = image
    if max(image.size) > 800:
        scene = image.copy()
        scene.thumbnail((800, 800))
    tokens = vision._ocr_tokens(scene, reader)
    if (
        narrow
        and not clipped
        and not blurred
        and any(
            t["complete"]
            and t["score"] >= 0.65
            and t["text"].upper().replace("I", "1") == narrow
            and _inside(main, t["bbox"])
            for t in tokens
        )
    ):
        word = narrow
        uncertain = False
    labels = [
        t["text"].strip()
        for t in tokens
        if t["complete"]
        and t["score"] >= 0.85
        and (not boxes or _inside(t["bbox"], boxes[0]["bbox"]))
    ]
    text = " ".join(labels)
    if NEGATIVE.search(text) or sum(t in text for t in PLATE_WORDS) >= 2:
        return None
    # An Er marker in one bank may sit next to another bank's set temperature.
    # Bare numbers still require an independent inspection signal below: some
    # panels permanently print "현재온도" above both temperatures and faults.
    if re.fullmatch(r"ER?[0-9]{2,3}", word):
        x, y, u, v = main
        for token in tokens:
            a, t, r, d = token["bbox"]
            if not (x < (a + r) / 2 < u and y - (v - y) / 2 <= d <= v):
                continue
            # Compression can corrupt the heading above the right-hand bank.
            separate_label = (
                word.startswith("ER")
                and a > (x + u) / 2
                and t < y
                and re.search("[가-힣]{2}", token["text"])
            )
            if separate_label or (token["score"] >= 0.75 and TEMPERATURE.search(token["text"])):
                # Do not let the generic reader reintroduce the joined number.
                return dict(
                    photo_type="CONTROLLER",
                    manufacturer=None,
                    controller_model=None,
                    model=None,
                    error_code=None,
                    guidance={"target": "DISPLAY", "reason": "UNREADABLE"},
                )
    models = {
        t["text"].strip().upper()
        for t in tokens
        if t["score"] >= 0.96
        and t["text"].strip() in labels
        and IDENTIFIER.fullmatch(t["text"].strip())
        and controller_maker(t["text"])
        and re.search(r"\d{2}", t["text"])
    }
    makers = known_makers(text)
    if len(models) > 1 or len(makers) > 1:
        return None
    model = next(iter(models), None)
    maker = next(iter(makers), None)
    if model and maker and controller_maker(model) != maker:
        return None
    strong = boxes and boxes[0]["score"] >= 0.70
    if (
        not boxes
        and maker == "DAESUNG"
        and "ERROR" in labels
        and re.fullmatch("A[A-Z0-9]", word)
        and remaining() >= 4
    ):
        # A neighbouring switch may look like another panel.
        strong = any(
            row["class"] == "boiler_controller"
            and all(_inside(b["box"], row["bbox"]) for b in blocks)
            and any(t["text"] == "ERROR" and _inside(t["bbox"], row["bbox"]) for t in tokens)
            for row in devices(image, 640)
        )
    controls = sum(t in text for t in CONTROLS)
    if appliance:
        # A generic HVAC enclosure alone is never enough evidence of a boiler.
        compact = "".join(text.split())
        if (
            maker not in {None, "DAESUNG"}
            or (model and controller_maker(model) != "DAESUNG")
            or "난방수온도조절" not in compact
            or not all(t in compact for t in ("가동", "외출"))
            or not (
                ("물보충" in compact and "온수" in compact) or {"DAESUNG", "CELTIC"} <= set(labels)
            )
        ):
            return None
    elif mixed and not (maker == "DAESUNG" and controls >= 3 and "물보충" in text.split()):
        return None
    if (
        not word
        and not (blurred or clipped)
        and len(boxes) == 1
        and (maker == "DAESUNG" or controller_maker(model) == "DAESUNG")
        and "난방수온도조절" in text
    ):
        word = _repeated_a_code(reads)
        if word:
            uncertain = False
    if (
        not (boxes or clipped or blurred)
        and display is not None
        and re.fullmatch(r"E[0-9]{3}", word)
        and main[2] - main[0] < 0.12
        and remaining() >= 3
    ):
        # A distant glossy panel may lose its outline. Cross-check logo, code and screen.
        screens = vision._display_detections(image, display)
        if len(screens) == 1 and screens[0]["class"] == "display" and screens[0]["score"] >= 0.75:
            screen = screens[0]["bbox"]
            verified = [
                t["text"]
                for t in tokens
                if t["complete"] and t["score"] >= 0.8 and _inside(t["bbox"], screen)
            ]
            strong = (
                known_makers(" ".join(verified)) == {"KD_NAVIEN"}
                and word in verified
                and all(_inside(b["box"], screen) for b in blocks)
            )
    vertical = False
    # Portrait close-ups can omit the enclosure. Recheck the logo at native
    # scale only when the error prefix and digit bank agree across resolutions.
    if (
        not (boxes or maker or model or clipped or blurred)
        and re.fullmatch(r"[0-9]{2,3}", word)
        and {"설정", "전원"}.issubset(labels)
        and image.width < image.height
        and remaining() >= 5
        and sum(
            all(
                any(sum(s.upper() == key and p >= 0.95 for s, p in b["ocr"]) >= 2 for b in group)
                for key in ("ER", word)
            )
            for group in reads.values()
        )
        >= 2
        and _inspection(scene, tokens, reads, word)
    ):
        top = image.crop((0, 0, image.width, image.width))
        top.thumbnail((800, 800))
        header = " ".join(
            t["text"]
            for t in vision._ocr_tokens(top, reader)
            if t["complete"] and t["score"] >= 0.85 and t["bbox"][3] < 0.3
        )
        vertical = len(known_makers(header)) == 1 and not NEGATIVE.search(header)
    # Two adjacent digit banks can read as a single invented code on fallback.
    # Return only a retake hint, never either number as a fault.
    if (
        not (strong or model or maker)
        and controls >= 2
        and re.fullmatch("0[1-9]", word)
        and any(
            t["complete"]
            and t["score"] >= 0.95
            and re.fullmatch(word + r"\s+[0-9]{2}", t["text"].strip())
            and _inside(main, t["bbox"])
            for t in tokens
        )
    ):
        return dict(
            photo_type="CONTROLLER",
            manufacturer=None,
            controller_model=None,
            model=None,
            error_code=None,
            guidance={"target": "DISPLAY", "reason": "UNREADABLE"},
        )
    paired = (
        word.isdigit()
        and word.startswith("0")
        and word != "00"
        and "운전" in labels
        and "확인" in labels
        and word in labels
        and _inspection(scene, tokens, reads, word)
    )
    # On some multi-room panels the frame is cropped out. Both the marker
    # and digits must be inside one display, not adjacent room labels.
    if (
        not (boxes or model or maker or blurred or clipped)
        and display is not None
        and re.fullmatch("[0-9]{2}", word)
        and {"방선택", "난방", "외출", "예약"}.issubset(labels)
        and _inspection(scene, tokens, reads, word)
        and remaining() >= 3
    ):
        screens = vision._display_detections(image, display)
        vertical = (
            len(screens) == 1
            and screens[0]["class"] == "display"
            and screens[0]["score"] >= 0.9
            and all(_inside(b["box"], screens[0]["bbox"]) for b in blocks)
            and sum(
                any(s.upper() == "ER" and p >= 0.95 for b in group for s, p in b["ocr"])
                for group in reads.values()
            )
            >= 2
        )
    if not (
        strong
        or vertical
        or paired
        or (controls >= 2 and (model or maker or (word.startswith("E") and controls >= 3)))
    ):
        return None
    if word in {"A", "AA"} and maker and maker != "DAESUNG":
        return None
    if re.fullmatch("[0-9]{2,3}E", word) and not (strong and (controls or model or maker)):
        return None
    panel = boxes[0]["bbox"] if len(boxes) == 1 and maker in {None, "KD_NAVIEN"} else None
    if word.isdigit() and not blurred and not _inspection(scene, tokens, reads, word, panel):
        if not word.startswith("0") or word == "00":
            word = ""
        else:
            uncertain = True
    # Exposure correction alone is never sufficient to publish a model ID.
    adjusted = original is not None and original is not image
    first = model
    if adjusted:
        model = None
    if (
        word
        and not (model or clipped or uncertain or blurred)
        and single
        and strong
        and reader is not None
        and remaining() >= 9
    ):
        checked = _printed_model(
            vision, original if adjusted else image, reader, boxes[0]["bbox"], maker
        )
        if not first or first == checked:
            model = checked
    result = dict(
        photo_type="CONTROLLER",
        manufacturer=maker,
        controller_model=model,
        model=None,
        error_code=word.removeprefix("ER") or None,
    )
    if uncertain or blurred:
        result.update(
            error_code=None,
            guidance={"target": "DISPLAY", "reason": "BLUR_LIKELY" if blurred else "UNREADABLE"},
        )
    return result
