import re


def overlap(inner, outer):
    a, b, c, d = inner
    w, x, y, z = outer
    area = max(0.0, min(c, y) - max(a, w)) * max(0.0, min(d, z) - max(b, x))
    return area / ((c - a) * (d - b))


def expand(box, margin):
    a, b, c, d = box
    return (
        max(0.0, a - margin * (c - a)),
        max(0.0, b - margin * (d - b)),
        min(1.0, c + margin * (c - a)),
        min(1.0, d + margin * (d - b)),
    )


def native(box, view):
    a, b, c, d = view
    x, y, z, w = box
    return a + x * (c - a), b + y * (d - b), a + z * (c - a), b + w * (d - b)


def clipped(image, box):
    return image.crop(tuple(round(x * image.size[i % 2]) for i, x in enumerate(box)))


def build(v, controller_weights, word_weights, display, counts):
    import torch

    from . import load_detector
    from .lcd_word_type import encoding, word_class
    from .learned_display import _display_input, recognize_display

    controller = load_detector(controller_weights)
    if controller.task != "detect" or "boiler_controller" not in controller.names.values():
        raise ValueError("partial-display fallback needs an independent controller detector")
    with word_weights.open("rb") as stream:
        word_net = torch.jit.load(stream, map_location="cpu").eval()
    with torch.inference_mode():
        probe = word_net(torch.zeros(1, 1, 32, 32))
        if probe.shape != (1, 2) or not probe.isfinite().all():
            raise ValueError("two class LCD word classifier required")
    detectors, display_det = v._detections, v._display_detections

    def is_fault_word(image, box):
        with torch.inference_mode():
            score = word_net(encoding(clipped(image, expand(box, 0.02)))[None]).softmax(-1)[0, 1]
        return bool(score >= 0.90)

    v.is_fault_word = is_fault_word

    def words(image, reader, remaining, state, glyph):
        if state is None or glyph is None or remaining() < 6.0:
            return None
        # The parent path uses the old full-context state. Here a physically isolated
        # word must agree with two reads and an independently trained optical classifier.
        glyph = getattr(glyph, "stock", glyph)
        counts["partial_word_considered"] += 1
        output = controller.predict(
            source=image, conf=0.50, imgsz=384, device="cpu", iou=0.50, verbose=False
        )[0]
        holders = [row for row in detectors(output, *image.size) if row["class"] != "display"]
        if len(holders) != 1 or holders[0]["class"] != "boiler_controller":
            return None
        screens = display_det(image, display)
        if len(screens) != 1 or screens[0]["class"] != "display" or screens[0]["score"] < 0.85:
            return None
        screen, holder = screens[0]["bbox"], holders[0]["bbox"]
        # This branch is for clips where the broad display overhangs the enclosure.
        if v._inside(screen, holder) or overlap(screen, holder) < 0.90:
            return None
        remaining()
        photo = clipped(image, screen)
        photo.thumbnail((900, 900))
        text = [
            row for row in v._ocr_tokens(photo, reader) if row["complete"] and row["score"] >= 0.85
        ]
        marks = {
            word
            for row in text
            for word in re.findall(r"설정|현재|난방|온수|실내|온도", row["text"])
        }
        alpha = [native(row["bbox"], screen) for row in text if word_class(row["text"]) == 1]
        temp = [native(row["bbox"], screen) for row in text if word_class(row["text"]) == 0]
        if len(marks) < 2 or len(alpha) != 1 or not temp:
            return None
        (word,) = alpha
        if not v._inside(word, holder, margin=0):
            return None
        together = torch.stack([encoding(clipped(image, expand(word, m))) for m in (0.02, 0.17)])
        with torch.inference_mode():
            probabilities = word_net(together).softmax(-1)[:, 1]
        if not bool(torch.isfinite(probabilities).all() and (probabilities >= 0.90).all()):
            return None
        remaining()

        def code(box):
            return recognize_display(state, image, box, glyph)

        left, right = code(word), code(expand(word, 0.035))
        if left != right or left[0] != "ERROR" or word_class(left[1]) != 1:
            return None
        # A different live digit bank, independently confirmed by English glyph OCR,
        # protects against treating all visible text or a serial-like label as a fault.
        for other in temp[:3]:
            if overlap(word, other) > 0.15 or not v._inside(other, holder, margin=0):
                continue
            remaining()
            first, second = (
                glyph.read(_display_input(image, box)[0]) for box in (other, expand(other, 0.035))
            )
            if first == second and word_class(first) == 0:
                counts["partial_word_confirmed"] += 1
                return left[1]
        return None

    return words
