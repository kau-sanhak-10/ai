from collections import Counter
from copy import copy

from .learned_display import display_code


def ocr_shape(text):
    """Features from GlyphOCR.read, not a replacement transcription."""
    if not isinstance(text, str) or display_code(text) is None:
        return [0.0] * 5
    tokens = text.split()
    merged = "".join(tokens)
    n = len(merged)
    return [
        1.0,
        sum(ch.isalpha() for ch in merged) / n,
        sum(ch.isdigit() for ch in merged) / n,
        n / 8.0,
        float(len(tokens) > 1),
    ]


def native_ocr_shape(glyph, pixels, crop, fit):
    """Use the same two-resolution character evidence as the final reader, without emitting text."""
    probe = copy(glyph)
    probe.counts = Counter()
    found = probe._read_banks(pixels, crop, fit, None, probe.find_banks)
    if found is None and probe.fallback_banks is not None:
        found = probe._read_banks(pixels, crop, fit, None, probe.fallback_banks)
    stock = probe.stock.read(pixels) if found is None else None
    if found is None and probe.complement:
        found = probe.verified_complement(pixels, crop, fit, stock)
        glyph.counts.update(
            {key: value for key, value in probe.counts.items() if key.startswith("complement_")}
        )
    if found is None and probe.oblique_banks is not None:
        found = probe.verified_oblique(pixels, crop, fit)
        glyph.counts.update(
            {key: value for key, value in probe.counts.items() if key.startswith("oblique_")}
        )
    values = ocr_shape(found if found is not None else stock)
    values[-1] = float(found is not None)
    return values
