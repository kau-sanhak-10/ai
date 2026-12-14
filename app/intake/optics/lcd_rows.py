import re
from itertools import permutations

from .lcd_banks import code_from_banks, decode_bank_crops
from .stacked import crop_bank, overlap, stacked

THRESHOLD = 0.90


def stable_row(box, proposals, join_fragments):
    a, b, c, d = box
    w, h = c - a, d - b

    def stable(other):
        x_min, t, r, u = other
        return (
            overlap(box, other) >= 0.72
            and 0.72 <= h / (u - t) <= 1 / 0.72
            and 0.72 <= w / (r - x_min) <= 1 / 0.72
        )

    complete = [other for other in proposals if stable(other)]
    if complete or not join_fragments:
        return complete[0] if len(complete) == 1 else None
    pieces = sorted(
        (x_min, t, r, u)
        for x_min, t, r, u in proposals
        if 0.56 * h <= u - t <= 1.12 * h
        and 0.10 * w <= r - x_min < 0.72 * w
        and a - 0.08 * w <= x_min < r <= c + 0.08 * w
        and b - 0.08 * h <= t < u <= d + 0.08 * h
    )
    if not 2 <= len(pieces) <= 3:
        return None
    for left, right in zip(pieces, pieces[1:], strict=False):
        if (
            left[2] >= right[2]
            or right[0] - left[2] > 0.25 * w
            or left[2] - right[0] > 0.40 * min(left[2] - left[0], right[2] - right[0])
            or min(left[3], right[3]) - max(left[1], right[1])
            < 0.66 * min(left[3] - left[1], right[3] - right[1])
        ):
            return None
    union = (
        min(x[0] for x in pieces),
        min(x[1] for x in pieces),
        max(x[2] for x in pieces),
        max(x[3] for x in pieces),
    )
    return union if stable(union) else None


def valid_pairs(first, second, roles, size, join_fragments=False):
    def native(box):
        return tuple(x * size[i % 2] for i, x in enumerate(box))

    partners = [stable_row(a, second, join_fragments) for a in first]
    pairs = []
    for top, digits in permutations(range(len(first)), 2):
        a, b = first[top], first[digits]
        h1, h2 = a[3] - a[1], b[3] - b[1]
        if (
            roles[top] != 1
            or roles[digits] != 0
            or not stacked((a, b))
            or not 0.72 <= h1 / h2 <= 1 / 0.72
            or b[1] - a[3] > 1.25 * max(h1, h2)
        ):
            continue
        u, v = partners[top], partners[digits]
        if u is not None and v is not None and stacked((u, v)):
            pairs.append(((native(a), native(b)), (native(u), native(v))))
    return pairs[0] if len(pairs) == 1 else None


def optical_words(recognizer, images, *, minimum=None):
    from .glyph_ocr import OCR_CONFIDENCE

    results = recognizer.predict(
        input=[rgb[:, :, ::-1].copy() for rgb in images], batch_size=len(images)
    )
    if not isinstance(results, list) or len(results) != len(images):
        return [None] * len(images)
    words = []
    for result in results:
        raw = getattr(result, "json", None)
        raw = raw.get("res", raw) if isinstance(raw, dict) else {}
        score, text = raw.get("rec_score"), raw.get("rec_text")
        words.append(
            text.strip().upper()
            if isinstance(score, (float, int))
            and not isinstance(score, bool)
            and (OCR_CONFIDENCE if minimum is None else minimum) <= score <= 1
            and isinstance(text, str)
            else None
        )
    return words


def lexical_role(text):
    if text is not None and re.fullmatch(r"E[0-9R]", text):
        return 1
    if text is not None and re.fullmatch(r"[0-9]{2}", text):
        return 0
    return None


def load_roles(path, *, join_fragments=False, glyph_region=None, text_mode=False):
    import torch
    from PIL import Image

    from .lcd_word_type import encoding
    from .reader import _ocr_tokens

    text_model = None
    if text_mode:
        from .glyph_ocr import load_glyph_ocr

        text_model = load_glyph_ocr(glyph_region, path).recognizer
    else:
        model = torch.jit.load(str(path), map_location="cpu").eval()
        with torch.inference_mode():
            test = model(torch.zeros(1, 1, 32, 32))
        if test.shape != (1, 3) or not test.isfinite().all():
            raise ValueError("expected three finite LCD row roles")

    def read(crop, _fit, engine, english, alternate, counts):
        corroborate = text_model if text_model is not None else alternate
        if english is corroborate or not 0.30 <= crop.width / crop.height <= 0.95:
            return None
        counts["rows_optical_considered"] += 1
        reader = engine()
        first = [tuple(t["bbox"]) for t in _ocr_tokens(crop, reader)]
        if not 2 <= len(first) <= 12:
            return None
        rects = [tuple(x * crop.size[i % 2] for i, x in enumerate(box)) for box in first]
        tiles = [crop_bank(crop, rect, padding) for rect in rects for padding in (0.05, 0.12)]
        if text_model is not None:
            optical = optical_words(text_model, tiles)
            roles = [
                lexical_role(a) if a == b else None
                for a, b in zip(optical[::2], optical[1::2], strict=True)
            ]
        else:
            with torch.inference_mode():
                conf, picked = (
                    model(torch.stack([encoding(Image.fromarray(tile)) for tile in tiles]))
                    .softmax(-1)
                    .max(-1)
                )
            roles = [
                int(a) if a == b and p >= THRESHOLD and q >= THRESHOLD else None
                for a, b, p, q in zip(picked[::2], picked[1::2], conf[::2], conf[1::2], strict=True)
            ]
        if not (1 in roles and 0 in roles):
            counts["rows_roles_unconfirmed"] += 1
            return None
        scale = min(1.55, 900 / max(crop.size))
        if scale <= 1.0:
            return None
        larger = crop.resize(tuple(round(x * scale) for x in crop.size), Image.Resampling.BICUBIC)
        second = [tuple(t["bbox"]) for t in _ocr_tokens(larger, reader)]
        pair = valid_pairs(first, second, roles, crop.size, join_fragments=join_fragments)
        if pair is None:
            counts["rows_unique_geometry_unconfirmed"] += 1
            return None
        a, b = pair
        first_read = decode_bank_crops(english, [crop_bank(crop, box, 0.05) for box in a])
        confirmed = decode_bank_crops(corroborate, [crop_bank(crop, box, 0.12) for box in b])
        if (
            first_read is None
            or first_read != confirmed
            or not re.fullmatch(r"E[0-9R]", confirmed[0])
            or not re.fullmatch(r"[0-9]{2}", confirmed[1])
        ):
            counts["rows_glyph_disagreement"] += 1
            return None
        code = code_from_banks(confirmed)
        if code:
            counts["rows_optical_confirmed"] += 1
        return code

    return read
