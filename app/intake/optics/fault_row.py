import re


def token(text):
    value = " ".join(text.upper().split()) if isinstance(text, str) else ""
    # Keep a visibly separated ER marker; never invent the missing space or letter.
    return (
        value
        if re.fullmatch(r"(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{2,5}|ER [0-9]{1,3}", value)
        else None
    )


def valid_extent(box, fit):
    a, b, c, d = box
    left, top, right, bottom = fit
    if not (left / 128 <= a < c <= right / 128 and top / 48 <= b < d <= bottom / 48):
        return False
    w, h = (c - a) * 256, (d - b) * 96
    return w * h >= 120 and 1.2 <= w / h <= 9


def load_fault_row(path):
    import cv2
    import numpy as np
    import torch

    from .glyph_ocr import OCR_CONFIDENCE
    from .lcd_banks import native_bounds, native_mask_input
    from .stacked import crop_bank

    model = torch.jit.load(str(path), map_location="cpu").eval()
    with torch.inference_mode():
        probe = model(torch.zeros(1, 3, 96, 256))
    if probe.shape not in ((1, 5), (1, 1, 96, 256)) or not probe.isfinite().all():
        raise ValueError("expected one finite fault-row box or mask")

    def mask_box(heat):
        states, tags, stats, _ = cv2.connectedComponentsWithStats(
            (heat >= 0.55).astype(np.uint8), connectivity=8
        )
        if states < 2:
            return None
        areas = stats[1:, cv2.CC_STAT_AREA]
        chosen = int(areas.argmax())
        if areas[chosen] < max(120, 0.8 * areas.sum()) or heat[tags == chosen + 1].max() < 0.80:
            return None
        x, y, w, h, _ = stats[chosen + 1]
        return x / 256, y / 96, (x + w) / 256, (y + h) / 96

    def read(crop, fit, english, alternate, counts):
        if english is alternate or english is None or alternate is None:
            return None
        counts["whole_fault_row_considered"] += 1
        with torch.inference_mode():
            pred = model(native_mask_input(crop, fit)[None])
        if pred.shape != probe.shape or not pred.isfinite().all():
            return None
        if pred.shape == (1, 5):
            score, *box = pred[0].sigmoid().tolist()
            if score < 0.80:
                counts["whole_fault_row_presence_reject"] += 1
                return None
        else:
            box = mask_box(pred[0, 0].sigmoid().numpy())
        if (
            box is None
            or not valid_extent(box, fit)
            or not (mapped := native_bounds(box, fit, crop.size))
        ):
            counts["whole_fault_row_extent_reject"] += 1
            return None
        counts["whole_fault_row_located"] += 1
        chips = [crop_bank(crop, mapped[1], pad)[:, :, ::-1].copy() for pad in (0.04, 0.10)]
        observations = []
        for recognizer in (english, alternate):
            results = recognizer.predict(input=chips, batch_size=2)
            if not isinstance(results, list) or len(results) != 2:
                return None
            for row in results:
                raw = getattr(row, "json", None)
                raw = raw.get("res", raw) if isinstance(raw, dict) else None
                if not isinstance(raw, dict):
                    return None
                confidence = raw.get("rec_score")
                value = token(raw.get("rec_text"))
                if not (
                    isinstance(confidence, (float, int))
                    and not isinstance(confidence, bool)
                    and OCR_CONFIDENCE <= confidence <= 1
                    and value
                ):
                    counts["whole_fault_row_optical_reject"] += 1
                    return None
                observations.append(value)
        if len(set(observations)) != 1:
            counts["whole_fault_row_disagreed"] += 1
            return None
        counts["whole_fault_row_verified"] += 1
        return observations[0]

    return read
