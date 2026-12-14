from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from torch import Tensor
import math
import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Literal

from PIL import Image

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

SIZE = (128, 48)

STATE_CONFIDENCE = 0.90

CHAR_CONFIDENCE = 0.80


def display_code(text: str) -> str | None:
    """Interpret a separated LCD error marker without deleting compact code prefixes."""
    # A single bare digit may be the tail of a temperature. Explicit ER + digit is distinct.
    if not 1 <= len(text) <= 8 or text == "ER" or re.fullmatch("[0-9]", text):
        return None
    if marker := re.fullmatch(r"ER +([0-9]{1,3})", text):
        return marker[1]
    return text if all(char in CHARS for char in text) else None


def prepare_display(image: Image.Image, bbox: "Sequence[float]") -> "Tensor":
    """Pad a normalized xyxy screen box 15%, then letterbox to RGB 3×48×128."""
    return _display_input(image, bbox)[0]


def _display_input(image: Image.Image, bbox: "Sequence[float]"):
    import numpy as np
    import torch

    x1, y1, x2, y2 = bbox
    if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
        raise ValueError("display box must be normalized xyxy")
    w, h = image.size
    dx, dy = 0.15 * (x2 - x1), 0.15 * (y2 - y1)
    crop = image.crop(
        (
            max(0, math.floor((x1 - dx) * w)),
            max(0, math.floor((y1 - dy) * h)),
            min(w, math.ceil((x2 + dx) * w)),
            min(h, math.ceil((y2 + dy) * h)),
        )
    ).convert("RGB")
    scale = min(SIZE[0] / crop.width, SIZE[1] / crop.height)
    size = (max(1, round(crop.width * scale)), max(1, round(crop.height * scale)))
    left, top = (SIZE[0] - size[0]) // 2, (SIZE[1] - size[1]) // 2
    canvas = Image.new("RGB", SIZE)
    canvas.paste(crop.resize(size, Image.Resampling.BILINEAR), (left, top))
    pixels = torch.from_numpy(np.array(canvas)).permute(2, 0, 1).float().div_(255)
    return pixels, crop, (left, top, left + size[0], top + size[1])


@lru_cache(maxsize=1)
def load_display_reader(path: Path):
    import torch

    if not path.is_file():
        raise RuntimeError("학습된 표시창 모델 파일이 배치되지 않았습니다")
    # Let Python open the path; the native loader cannot open some Unicode paths on Windows.
    with path.open("rb") as model:
        return torch.jit.load(model, map_location="cpu").eval()


@lru_cache(maxsize=1)
def load_display_locator(path: Path):
    from . import load_detector

    if not path.is_file():
        raise RuntimeError("학습된 표시창 탐지 모델 파일이 배치되지 않았습니다")
    model = load_detector(path)
    if model.task != "detect" or set(model.names.values()) not in ({"display"}, {"LCD display"}):
        raise RuntimeError("표시창 탐지 가중치는 display 단일 클래스 탐지 모델이어야 합니다")
    return model


def recognize_display(
    reader,
    image: Image.Image,
    bbox: "Sequence[float]",
    glyph_ocr=None,
    *,
    glyph_original_pixels=False,
    retry_word=None,
) -> tuple[Literal["NORMAL", "ERROR", "UNKNOWN"], str | None]:
    import torch

    with torch.inference_mode():
        pixels, crop, letterbox = _display_input(image, bbox)
        output = reader(pixels.unsqueeze(0))
        if glyph_ocr is not None and isinstance(output, torch.Tensor):
            scores, codes = output, None
        elif isinstance(output, tuple) and len(output) == 2:
            scores, codes = output
            if (
                not isinstance(codes, torch.Tensor)
                or not codes.is_floating_point()
                or codes.ndim != 3
                or codes.shape[0] != 1
                or codes.shape[1] < 1
                or codes.shape[2] != len(CHARS) + 1
                or not codes.isfinite().all()
            ):
                raise RuntimeError("표시창 학습 모델의 출력 형식이 맞지 않습니다")
        else:
            raise RuntimeError("표시창 학습 모델의 출력 형식이 맞지 않습니다")
        if (
            not isinstance(scores, torch.Tensor)
            or not scores.is_floating_point()
            or scores.shape != (1, 2)
            or not scores.isfinite().all()
        ):
            raise RuntimeError("표시창 학습 모델의 출력 형식이 맞지 않습니다")
        normal, error = scores.softmax(-1)[0].tolist()
        if normal >= STATE_CONFIDENCE:
            return "NORMAL", None
        if error < STATE_CONFIDENCE:
            return "UNKNOWN", None
        if glyph_ocr is not None:
            # Read a code only after the full display has independently indicated a fault.
            text = (
                glyph_ocr.read(pixels, original_crop=crop, letterbox=letterbox)
                if glyph_original_pixels
                else glyph_ocr.read(pixels)
            )
            if isinstance(text, str) and display_code(text) is not None:
                return "ERROR", text
            if text is None and retry_word is not None and (candidate := retry_word()):
                return "ERROR", candidate
            return "UNKNOWN", None
        assert codes is not None
        probabilities, ids = codes.softmax(-1)[0].max(-1)

    # CTC repeats merge unless a blank separates them; use the strongest token step.
    code, confidence = [], []
    previous = 0
    for i, score in zip(ids.tolist(), probabilities.tolist(), strict=True):
        if i:
            if i != previous:
                code.append(CHARS[i - 1])
                confidence.append(score)
            else:
                confidence[-1] = max(confidence[-1], score)
        previous = i
    if 1 <= len(code) <= 8 and min(confidence) >= CHAR_CONFIDENCE:
        return "ERROR", "".join(code)
    return "UNKNOWN", None
