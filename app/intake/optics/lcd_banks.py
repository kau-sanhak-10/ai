import math
import re
from collections import Counter

import torch


def native_bounds(box, fit, size):
    from .learned_display import SIZE

    x_min, t, r, b = fit
    w, h = size
    if not (0 <= x_min < r <= SIZE[0] and 0 <= t < b <= SIZE[1] and w > 0 and h > 0):
        return None
    x1, y1, x2, y2 = (q * n for q, n in zip(box, SIZE * 2, strict=True))
    x1, y1, x2, y2 = max(x1, x_min), max(y1, t), min(x2, r), min(y2, b)
    if x2 - x1 < 3 or y2 - y1 < 4:
        return None
    tiny = (math.floor(x1), math.floor(y1), math.ceil(x2), math.ceil(y2))
    real = (
        math.floor((x1 - x_min) * w / (r - x_min)),
        math.floor((y1 - t) * h / (b - t)),
        math.ceil((x2 - x_min) * w / (r - x_min)),
        math.ceil((y2 - t) * h / (b - t)),
    )
    return tiny, real


def decode_bank_crops(recognizer, crops):
    from .glyph_ocr import OCR_CONFIDENCE, fit_glyph

    data = recognizer.predict(
        input=[fit_glyph(rgb[:, :, ::-1].copy()) for rgb in crops], batch_size=len(crops)
    )
    if not isinstance(data, list) or len(data) != len(crops):
        return None
    words = []
    for row in data:
        value = getattr(row, "json", None)
        value = value.get("res", value) if isinstance(value, dict) else None
        if not isinstance(value, dict):
            return None
        text, raw = value.get("rec_text"), value.get("rec_score")
        if not isinstance(text, str) or isinstance(raw, bool):
            return None
        try:
            p = float(raw)
        except (ValueError, TypeError, OverflowError):
            return None
        text = text.strip().upper()
        if not OCR_CONFIDENCE <= p <= 1 or not re.fullmatch("[A-Z0-9]{1,4}", text):
            return None
        words.append(text)
    return tuple(words)


def code_from_banks(words):
    from .learned_display import display_code

    if not words or len(words) != 2:
        return None
    left, right = words
    # Two numeric banks can just be temperatures; require visible alphabetic AND numeric evidence.
    if not re.fullmatch("(?=.*[A-Z])(?=.*[0-9])[A-Z0-9]{2,8}", left + right):
        return None
    return display_code(left + " " + right) or display_code(left + right)


def numeric_agreement(native, small):
    return (
        native
        if native is not None and native == small and re.fullmatch(r"[0-9]{2}", native)
        else None
    )


def native_mask_input(crop, fit):
    """Use the stored camera pixels at 2× the stock display letterbox size."""
    import numpy as np
    import torch
    from PIL import Image, ImageOps

    x_min, t, r, b = fit
    if not (0 <= x_min < r <= 128 and 0 <= t < b <= 48):
        raise ValueError("invalid display letterbox")
    gray = ImageOps.autocontrast(crop.convert("L"), cutoff=2)
    view = Image.new("L", (256, 96))
    view.paste(
        gray.resize((2 * (r - x_min), 2 * (b - t)), Image.Resampling.BILINEAR), (2 * x_min, 2 * t)
    )
    return torch.from_numpy(np.array(view)).float().div_(255).expand(3, -1, -1)


def mask_bank_boxes(logits, *, coherent=False, validate=None):
    """Each learned mask must support one non-overlapping word."""
    import torch

    if (
        logits.ndim != 4
        or logits.shape[:2] not in ((1, 2), (1, 3))
        or logits.shape[2:] not in ((48, 128), (96, 128), (96, 256))
        or not logits.isfinite().all()
    ):
        return None
    boxes = []
    height, width = logits.shape[2:]
    heatmaps = logits[0].softmax(0)[1:] if logits.shape[1] == 3 else logits[0].sigmoid()
    for heat in heatmaps:
        pixels = heat >= 0.55
        if coherent:
            import cv2

            states, tags, stats, _ = cv2.connectedComponentsWithStats(
                pixels.byte().cpu().numpy(), connectivity=8
            )
            if states <= 1:
                return None
            areas = stats[1:, cv2.CC_STAT_AREA]
            pick = int(areas.argmax())
            if areas[pick] < 0.80 * areas.sum():
                return None
            pixels = torch.from_numpy(tags == pick + 1).to(heat.device)
        y, x = torch.where(pixels)
        if x.numel() < 30 * height * width // (48 * 128) or float(heat[pixels].max()) < 0.80:
            return None
        boxes.append(
            (
                float(x.min()) / width,
                float(y.min()) / height,
                float(x.max() + 1) / width,
                float(y.max() + 1) / height,
            )
        )
    return tuple(boxes) if (validate or valid_pair)(boxes) else None


def native_bank_boxes(finder, crop, fit):
    boxes = finder(native_mask_input(crop, fit))
    x_min, t, r, b = fit
    if boxes and all(
        x_min / 128 <= a < c <= r / 128 and t / 48 <= y < z <= b / 48 for a, y, c, z in boxes
    ):
        return boxes
    return None


def only_missing_glyphs(stock, candidate):
    if not stock:
        return True
    if not candidate or len(candidate) <= len(stock):
        return False
    if (stock[0], stock[-1]) != (candidate[0], candidate[-1]):
        return False
    ordered = iter(candidate)
    return all(ch in ordered for ch in stock)


def complementing_banks(first, second):
    """Recover real edge pixels only from overlapping proposals for the very same two banks."""

    if not first or not second or not valid_pair(first) or not valid_pair(second):
        return None
    merged = []
    for (a, b, c, d), (x, y, u, v) in zip(first, second, strict=True):
        shared = max(0.0, min(c, u) - max(a, x)) * max(0.0, min(d, v) - max(b, y))
        if shared < min((c - a) * (d - b), (u - x) * (v - y)) / 3:
            return None
        merged.append((min(a, x), min(b, y), max(c, u), max(d, v)))
    return tuple(merged) if valid_pair(merged) else None


class BankReader:
    def __init__(
        self,
        stock,
        find_banks,
        counts,
        bank_recognizer=None,
        *,
        full_slots=False,
        fallback_banks=None,
        complement=False,
        marker_banks=None,
        marker_native=False,
        oblique_banks=None,
        oblique_native=False,
        native_mask_banks=None,
        numeric=None,
        stacked=None,
        numeric_midscale=False,
        whole_fault_row=None,
    ):
        self.stock, self.find_banks, self.counts = stock, find_banks, counts
        self.bank_recognizer = stock.recognizer if bank_recognizer is None else bank_recognizer
        self.full_slots = full_slots
        self.fallback_banks = fallback_banks
        self.complement = complement
        self.marker_banks = marker_banks
        self.marker_native = marker_native
        self.oblique_banks = oblique_banks
        self.oblique_native = oblique_native
        self.native_mask_banks = native_mask_banks
        self.numeric = numeric
        self.stacked = stacked
        self.numeric_midscale = numeric_midscale
        self.whole_fault_row = whole_fault_row

    def warm(self):
        self.stock.warm()

    def read(self, pixels, *, original_crop=None, letterbox=None):
        self.counts["entered_after_fault_state"] += 1
        previous = self.stock.read(pixels)
        result = self._read_banks(pixels, original_crop, letterbox, previous, self.find_banks)
        if result is not None:
            return result
        if self.fallback_banks is not None:
            # The second trained geometry is only allowed when the original
            # application path had no text.
            self.counts["fallback_geometry_considered"] += 1
            result = self._read_banks(pixels, original_crop, letterbox, None, self.fallback_banks)
            if result is not None:
                self.counts["fallback_geometry_accepted"] += 1
                return result
        if self.oblique_banks is not None or self.native_mask_banks is not None:
            result = self.verified_oblique(pixels, original_crop, letterbox)
            if result is not None:
                return result
        if self.marker_banks is not None:
            self.counts["marker_geometry_considered"] += 1
            marker = self.marker_banks
            if self.marker_native:
                if original_crop is None or letterbox is None:
                    return None

                def marker(_):
                    return native_bank_boxes(self.marker_banks, original_crop, letterbox)

            result = self._read_banks(
                pixels, original_crop, letterbox, None, marker, marker_only=True
            )
            if result is not None:
                self.counts["marker_geometry_accepted"] += 1
        if (
            result is None
            and self.numeric is not None
            and original_crop is not None
            and letterbox is not None
        ):
            # This method is called only after the existing independent fault-state check.
            # Retain both stock OCR and state-fusion behavior; use the second locator
            # on abstentions only.
            self.counts["numeric_region_considered"] += 1
            reader = self.numeric
            small = reader.read(pixels)
            if small is not None and re.fullmatch(r"[0-9]{2}", small):
                result = numeric_agreement(
                    reader.read(pixels, original_crop=original_crop, letterbox=letterbox), small
                )
                if result:
                    self.counts["numeric_region_confirmed"] += 1
            if result is None and previous is None and self.numeric_midscale:
                from .numeric_scale import red_digits

                result = red_digits(
                    reader,
                    self.bank_recognizer,
                    pixels,
                    original_crop,
                    letterbox,
                    small,
                    self.counts,
                )
        if (
            result is None
            and previous is None
            and original_crop is not None
            and letterbox is not None
        ):
            for reader in (self.stacked, self.whole_fault_row):
                if reader is not None:
                    result = reader(
                        original_crop,
                        letterbox,
                        self.stock.recognizer,
                        self.bank_recognizer,
                        self.counts,
                    )
                    if result is not None:
                        return result
        return result

    def verified_oblique(self, pixels, crop, fit):
        from .learned_display import display_code

        if crop is None or fit is None:
            return None
        for finder, native, tag in (
            (self.oblique_banks, self.oblique_native, "oblique_geometry"),
            (self.native_mask_banks, True, "oblique_native_mask"),
        ):
            if finder is None:
                continue
            self.counts[tag + "_considered"] += 1
            route = (
                (lambda _, finder=finder: native_bank_boxes(finder, crop, fit))
                if native
                else finder
            )
            proposal = self._read_banks(pixels, crop, fit, None, route)
            if proposal is None:
                continue
            independent = self.stock.read(pixels, original_crop=crop, letterbox=fit)
            if not independent or display_code(independent) != display_code(proposal):
                self.counts[
                    "oblique_whole_display_disagreed"
                    if tag == "oblique_geometry"
                    else tag + "_disagreed"
                ] += 1
                continue
            self.counts[tag + "_confirmed"] += 1
            return proposal
        return None

    def verified_complement(self, pixels, crop, fit, stock_read):
        from .learned_display import display_code

        if (
            not self.complement
            or not self.full_slots
            or self.fallback_banks is None
            or not stock_read
        ):
            return None
        self.counts["complement_considered"] += 1
        boxes = complementing_banks(self.find_banks(pixels), self.fallback_banks(pixels))
        result = self._read_banks(pixels, crop, fit, None, lambda _: boxes) if boxes else None
        if result is None or display_code(result) != display_code(stock_read):
            return None
        self.counts["complement_verified"] += 1
        return result

    def _read_banks(self, pixels, original_crop, letterbox, previous, finder, *, marker_only=False):
        import numpy as np

        from .learned_display import display_code

        boxes = finder(pixels)
        if boxes is None or original_crop is None or letterbox is None:
            self.counts["no_two_banks"] += 1
            return previous
        bounds = [native_bounds(box, letterbox, original_crop.size) for box in boxes]
        if any(x is None for x in bounds):
            self.counts["invalid_banks"] += 1
            return previous
        self.counts["two_banks"] += 1
        full = decode_bank_crops(
            self.bank_recognizer, [np.asarray(original_crop.crop(big)) for _, big in bounds]
        )
        if code_from_banks(full) is None:
            self.counts["no_native_words"] += 1
            return previous
        if self.full_slots and tuple(map(len, full)) != (2, 2):
            self.counts["incomplete_banks"] += 1
            return previous
        if marker_only and (full[0] != "ER" or not re.fullmatch(r"[0-9]{2}", full[1])):
            self.counts["marker_shape_unconfirmed"] += 1
            return previous
        canvas = pixels.permute(1, 2, 0).mul(255).round().byte().numpy()
        small = decode_bank_crops(
            self.bank_recognizer, [canvas[y:v, x:u] for (x, y, u, v), _ in bounds]
        )
        if full != small:
            self.counts["resolution_disagreement"] += 1
            return previous
        proposed = code_from_banks(full)
        if only_missing_glyphs(display_code(previous) if previous else None, proposed):
            self.counts["accepted_fill" if previous is None else "accepted_completion"] += 1
            return proposed
        self.counts["stock_kept"] += 1
        return previous


def install_bank_glyph(
    vision,
    checkpoint,
    rec_directory=None,
    glyph_region=None,
    *,
    full_slots=False,
    fallback_checkpoint=None,
    complement=False,
    marker_checkpoint=None,
    marker_native=False,
    oblique_checkpoint=None,
    oblique_native=False,
    native_mask_checkpoint=None,
    numeric_checkpoint=None,
    row_fragments=False,
    row_recognizer=None,
    numeric_midscale=False,
    whole_fault_row_checkpoint=None,
):
    import torch

    from .learned_display import SIZE

    def load(path, *, allow_mask=False, native=False, coherent=False):
        with path.open("rb") as f:
            model = torch.jit.load(f, map_location="cpu").eval()
        size = (SIZE[1] * 2, SIZE[0] * 2) if native else (SIZE[1], SIZE[0])
        with torch.inference_mode():
            proof = model(torch.zeros(1, 3, *size))
        if allow_mask and proof.shape in ((1, 2, *size), (1, 3, *size)) and proof.isfinite().all():

            def masked(pixels):
                with torch.inference_mode():
                    return mask_bank_boxes(model(pixels[None]), coherent=coherent)

            return masked
        if proof.shape != (1, 2, 5) or not proof.isfinite().all():
            raise ValueError("expected exactly two finite normalized glyph bank proposals")
        return lambda pixels: bank_boxes(model, pixels)

    find = load(checkpoint)
    fallback = load(fallback_checkpoint) if fallback_checkpoint else None
    marker = (
        load(marker_checkpoint, allow_mask=True, native=marker_native)
        if marker_checkpoint
        else None
    )
    oblique = (
        load(oblique_checkpoint, allow_mask=oblique_native, native=oblique_native)
        if oblique_checkpoint
        else None
    )
    native_mask = (
        load(native_mask_checkpoint, allow_mask=True, native=True, coherent=True)
        if native_mask_checkpoint
        else None
    )
    numeric_locator = None
    if numeric_checkpoint:
        from .glyph_ocr import GlyphOCR

        with numeric_checkpoint.open("rb") as f:
            numeric_locator = torch.jit.load(f, map_location="cpu").eval()
        with torch.inference_mode():
            probe = numeric_locator(torch.zeros(1, 3, SIZE[1], SIZE[0]))
        if probe.shape != (1, 1, SIZE[1], SIZE[0]) or not probe.isfinite().all():
            raise ValueError("expected a single learned numeric-mask channel")

    bank_ocr = None
    if rec_directory:
        from .glyph_ocr import load_glyph_ocr

        bank_ocr = load_glyph_ocr(glyph_region, rec_directory).recognizer

    counts = Counter()
    recognize = vision.recognize_display
    stacked = None
    if row_recognizer:
        from .lcd_rows import load_roles

        stacked = load_roles(
            row_recognizer, join_fragments=row_fragments, glyph_region=glyph_region, text_mode=True
        )

    whole_fault_row = None
    if whole_fault_row_checkpoint is not None:
        from .fault_row import load_fault_row

        whole_fault_row = load_fault_row(whole_fault_row_checkpoint)

    def glyph(stock, reader):
        optional = None
        if stock is not None and stacked is not None:

            def optional(crop, fit, english, alternate, counts):
                def engine():
                    return reader

                return stacked(crop, fit, engine, english, alternate, counts)

        return (
            BankReader(
                stock,
                find,
                counts,
                bank_ocr,
                full_slots=full_slots,
                complement=complement,
                fallback_banks=fallback,
                marker_banks=marker,
                marker_native=marker_native,
                oblique_banks=oblique,
                oblique_native=oblique_native,
                native_mask_banks=native_mask,
                numeric=GlyphOCR(numeric_locator, stock.recognizer) if numeric_locator else None,
                stacked=optional,
                numeric_midscale=numeric_midscale,
                whole_fault_row=whole_fault_row,
            )
            if stock is not None
            else None
        )

    def with_native(reader, image, bbox, glyph_ocr=None, **kwargs):
        if isinstance(glyph_ocr, BankReader):
            kwargs["glyph_original_pixels"] = True
        return recognize(reader, image, bbox, glyph_ocr, **kwargs)

    vision.glyph = glyph
    vision.recognize_display = with_native
    return counts


PAIR_CONFIDENCE = 0.80


def valid_pair(boxes):
    if len(boxes) != 2 or any(len(box) != 4 for box in boxes):
        return False
    for x0, y0, x1, y1 in boxes:
        if (
            not all(map(math.isfinite, (x0, y0, x1, y1)))
            or not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1)
            or not (0.04 <= x1 - x0 <= 0.65 and 0.10 <= y1 - y0 <= 0.92)
        ):
            return False
    return boxes[0][2] + 0.01 <= boxes[1][0]


def bank_boxes(net, pixels):
    """Input one stock CPU CHW float RGB display. Return two normalized canvas bounds or None."""
    with torch.inference_mode():
        pred = net(pixels[None])
    if (
        pred.shape != (1, 2, 5)
        or not pred.isfinite().all()
        or not (pred[0, :, 4] >= PAIR_CONFIDENCE).all()
    ):
        return None
    boxes = pred[0, :, :4].tolist()
    return tuple(tuple(b) for b in boxes) if valid_pair(boxes) else None
