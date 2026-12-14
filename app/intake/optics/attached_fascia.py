import re

from PIL import Image


def separate_marks(tag, fascia):
    a, b, c, d = tag
    x, y, u, v = fascia
    shared = min(c, u) - max(a, x)
    return shared >= 0.4 * min(c - a, u - x) and 0.0 <= y - d <= 1.6 * (d - b)


def read_attached_tag(vision, image, box, reader, remaining):
    from app.intake.vision_rules import MODEL_LABEL, SERIAL_LABEL, label_value

    from .families import family_for, normalize

    a, b, c, d = box
    accepted = []
    serial_heading = False
    # Fixed framings of the same learned region. No transcription coordinates or replacement text.
    for margin, scale in ((0.025, 1.0), (0.065, 1.4), (0.09, 1.7)):
        if (remaining() or 0.0) < 2.0:
            return None
        dx, dy = margin * (c - a), margin * (d - b)
        bounds = (max(0.0, a - dx), max(0.0, b - dy), min(1.0, c + dx), min(1.0, d + dy))
        chip = image.crop(tuple(round(x * n) for x, n in zip(bounds, image.size * 2, strict=True)))
        if chip.width < 40 or chip.height < 12:
            return None
        if scale != 1.0:
            chip = chip.resize(tuple(round(n * scale) for n in chip.size), Image.Resampling.BICUBIC)
        tokens = [
            row
            for row in vision._ocr_tokens(chip, reader)
            if row["complete"] and row["score"] >= 0.85
        ]
        title = [row for row in tokens if MODEL_LABEL.search(row["text"])]
        if len(title) == 1 and re.search(r"모\s*델\s*명", title[0]["text"]):
            value = label_value(title[0], tokens)
            if value:
                accepted.append(value)
        serial_heading |= any(SERIAL_LABEL.search(row["text"]) for row in tokens)
    if serial_heading and len(accepted) >= 2 and len({normalize(value) for value in accepted}) == 1:
        literal = normalize(accepted[0])
        if "-" in literal and family_for(literal, ["NCB353"]) == "NCB353":
            return accepted[0]
    return None


def attached_fascia_reader(vision, weights):
    from app.intake.vision_rules import bbox_valid

    from . import load_detector

    models = tuple(load_detector(path) for path in weights)
    labels = ("attached_model_tag", "navien_ncb353_fascia")
    if any(
        m.task != "detect" or set(m.names.values()) != {label}
        for m, label in zip(models, labels, strict=True)
    ):
        raise ValueError("expected separate learned tag and casing detectors")

    def one(model, image):
        result = model.predict(
            source=image, conf=0.50, imgsz=640, device="cpu", verbose=False, max_det=4
        )[0]
        rows = vision._detections(result, *image.size)
        return (
            rows[0]["bbox"]
            if len(rows) == 1 and rows[0]["score"] >= 0.50 and bbox_valid(rows[0]["bbox"])
            else None
        )

    def read(image, reader, remaining):
        if (remaining() or 0.0) < 8.0:
            return None
        tag = one(models[0], image)
        if not tag or (remaining() or 0.0) < 7.0:
            return None
        casing = one(models[1], image)
        if not casing or not separate_marks(tag, casing):
            return None
        return read_attached_tag(vision, image, tag, reader, remaining)

    return read
