import re

from .lcd_banks import decode_bank_crops, native_bounds


def agrees(small, full, scaled):
    if full is None or scaled is None or len(full) != 2 or len(scaled) != 2:
        return None
    word = full[0]
    return (
        word
        if (
            re.fullmatch(r"[0-9]{2}", word)
            and all(v == word for v in (*full, *scaled))
            and small in (None, word)
        )
        else None
    )


def red_digits(numeric, alternate, pixels, crop, fit, small, counts):
    import numpy as np
    import torch
    from PIL import Image

    from .glyph_ocr import MASK_CONFIDENCE

    if alternate is numeric.recognizer:
        return None
    with torch.inference_mode():
        mask = numeric.locator(pixels[None])
    if mask.shape != (1, 1, 48, 128) or not mask.isfinite().all():
        return None
    y, x = torch.where(mask[0, 0].sigmoid() >= MASK_CONFIDENCE)
    if x.numel() < 30:
        return None
    box = (int(x.min()) / 128, int(y.min()) / 48, (int(x.max()) + 1) / 128, (int(y.max()) + 1) / 48)
    pair = native_bounds(box, fit, crop.size)
    if pair is None:
        return None
    chip = crop.crop(pair[1])
    native = np.asarray(chip)
    h, w = native.shape[:2]
    if not (h >= 48 and w >= 48):
        return None
    values = native.astype(np.int16)
    red = (values[:, :, 0] >= 120) & (
        (values[:, :, 0] - np.maximum(values[:, :, 1], values[:, :, 2])) >= 65
    )
    if not (0.025 <= float(red.mean()) <= 0.6):
        return None
    medium = np.asarray(chip.resize((w // 2, h // 2), Image.Resampling.LANCZOS))
    counts["red_numeric_two_scales_considered"] += 1
    full = decode_bank_crops(numeric.recognizer, [native, medium])
    other = decode_bank_crops(alternate, [native, medium])
    value = agrees(small, full, other)
    if value:
        counts["red_numeric_two_scales_confirmed"] += 1
    return value
