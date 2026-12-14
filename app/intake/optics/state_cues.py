import math
import re
from collections import Counter
from functools import wraps

from PIL import Image


def context_tile(image, bbox):
    import numpy as np
    import torch

    x1, y1, x2, y2 = bbox
    if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
        raise ValueError("display box must be normalized xyxy")
    width, height = image.size
    dx, dy = x2 - x1, y2 - y1
    bounds = (
        max(0, math.floor((x1 - 0.35 * dx) * width)),
        max(0, math.floor((y1 - 0.20 * dy) * height)),
        min(width, math.ceil((x2 + 0.35 * dx) * width)),
        min(height, math.ceil((y2 + 1.40 * dy) * height)),
    )
    tile = image.crop(bounds).convert("RGB").resize((384, 192), Image.Resampling.BILINEAR)
    return torch.from_numpy(np.array(tile)).permute(2, 0, 1).float().div_(255), bounds


def expanded_state_view(box):
    a, b, c, d = box
    return (
        max(0.0, a - 0.08 * (c - a)),
        max(0.0, b - 0.07 * (d - b)),
        min(1.0, c + 0.075 * (c - a)),
        min(1.0, d + 0.08 * (d - b)),
    )


def concordant_fault_text(stock, pixels, crop, fit):
    # A temperature or a single incomplete group never qualifies this supplemental path.
    if stock is None:
        return None
    text = stock.read(pixels)
    if not isinstance(text, str) or not re.fullmatch(r"[A-Z][0-9]{2,4}", text):
        return None
    return text if stock.read(pixels, original_crop=crop, letterbox=fit) == text else None


def install_state_cue(vision, checkpoint, *, fusion_checkpoint=None, visual_supplement=None):
    import torch

    from .learned_display import STATE_CONFIDENCE, _display_input, prepare_display

    with checkpoint.open("rb") as source:
        model = torch.jit.load(source, map_location="cpu").eval()
    fusion = None
    native = False
    supplement = None
    if visual_supplement is not None:
        with visual_supplement.open("rb") as source:
            supplement = torch.jit.load(source, map_location="cpu").eval()
        with torch.inference_mode():
            probe = supplement(torch.zeros(2, 3, 48, 128))
        if probe.shape != (2, 2) or not probe.isfinite().all():
            raise ValueError("invalid supplemental visual state model")
    if fusion_checkpoint:
        from .state_evidence import native_ocr_shape, ocr_shape

        with fusion_checkpoint.open("rb") as source:
            fusion = torch.jit.load(source, map_location="cpu").eval()
        native = getattr(fusion, "native_evidence", False)
        if native:
            from .lcd_banks import BankReader
        with torch.inference_mode():
            probe = fusion(
                torch.zeros(1, 3, 48, 128), torch.zeros(1, 3, 192, 384), torch.zeros(1, 5)
            )
        if probe.shape != (1, 2) or not probe.isfinite().all():
            raise ValueError("invalid learned state fusion output")
    recognize = vision.recognize_display
    counts = Counter()

    @wraps(recognize)
    def recognize_with_context(_reader, image, bbox, *args, **kwargs):
        tile, _ = context_tile(image, bbox)
        context = tile.unsqueeze(0)

        def read(pixels):
            scores = model(pixels, context)
            counts["forward"] += 1
            normal, fault = scores.softmax(-1)[0].tolist()
            if fusion is not None and max(normal, fault) < STATE_CONFIDENCE:
                counts["fusion_eligible"] += 1
                glyph = args[0] if args else kwargs.get("glyph_ocr")
                if native:
                    values = [0.0] * 5
                    if isinstance(glyph, BankReader):
                        _, crop, fit = _display_input(image, bbox)
                        values = native_ocr_shape(glyph, pixels[0], crop, fit)
                    if values[-1]:
                        counts["fusion_dual_evidence"] += 1
                else:
                    stock = getattr(glyph, "stock", glyph)
                    text = stock.read(pixels[0]) if stock is not None else None
                    values = ocr_shape(text)
                # Native fusion is a second opinion only when both scales agree on both banks.
                # A stock read can be a temperature; use it for training contrast,
                # never for promotion.
                if values[0] and (not native or values[-1]):
                    counts["fusion_forward"] += 1
                    features = torch.as_tensor(values, dtype=pixels.dtype).reshape(1, 5)
                    trial = fusion(pixels, context, features)
                    if trial.shape == (1, 2) and trial.isfinite().all():
                        p = float(trial.softmax(-1)[0, 1])
                        if p >= STATE_CONFIDENCE:
                            counts["fusion_confirmed_fault"] += 1
                            scores = trial
                            fault, normal = p, 1 - p
            if supplement is not None and max(normal, fault) < STATE_CONFIDENCE:
                counts["supplemental_state_considered"] += 1
                other = prepare_display(image, expanded_state_view(bbox))
                extra = supplement(torch.cat((pixels, other[None])))
                if (
                    extra.shape == (2, 2)
                    and extra.isfinite().all()
                    and (extra.softmax(-1)[:, 1] >= STATE_CONFIDENCE).all()
                ):
                    counts["supplemental_state_visual_agreed"] += 1
                    glyph = args[0] if args else kwargs.get("glyph_ocr")
                    _, crop, fit = _display_input(image, bbox)
                    if concordant_fault_text(getattr(glyph, "stock", glyph), pixels[0], crop, fit):
                        counts["supplemental_state_optical_agreed"] += 1
                        scores = extra[:1]
                        normal, fault = scores.softmax(-1)[0].tolist()
            counts[
                "state_qualified_error"
                if fault >= STATE_CONFIDENCE
                else "state_qualified_normal"
                if normal >= STATE_CONFIDENCE
                else "state_uncertain"
            ] += 1
            return scores

        return recognize(read, image, bbox, *args, **kwargs)

    vision.recognize_display = recognize_with_context
    return counts
