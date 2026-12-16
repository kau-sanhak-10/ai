import os
import shutil
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from torch import Tensor

from .learned_display import SIZE, display_code

MASK_CONFIDENCE = 0.55

OCR_CONFIDENCE = 0.80

MODEL_NAME = "en_PP-OCRv5_mobile_rec"

MODEL_FILES = ("inference.json", "inference.pdiparams", "inference.yml")


def fit_glyph(bgr):
    # One extra-wide crop otherwise expands the entire batch beyond the static graph.
    if bgr.shape[1] * 48 > bgr.shape[0] * 320:
        import cv2

        return cv2.resize(bgr, (320, 48), interpolation=cv2.INTER_LINEAR)
    return bgr


class GlyphOCR:
    def __init__(self, locator, recognizer):
        self.locator = locator
        self.recognizer = recognizer

    def warm(self) -> None:
        # A blank LCD may have no glyph region, so warm both engines independently.
        import numpy as np
        import torch

        with torch.inference_mode():
            self.locator(torch.zeros(1, 3, SIZE[1], SIZE[0]))
        self.recognizer.predict(input=np.zeros((48, 80, 3), dtype=np.uint8), batch_size=1)

    def read(self, pixels: "Tensor", *, original_crop=None, letterbox=None) -> str | None:
        """Read one display crop (CPU RGB float CHW, 0..1); abstain without enough evidence."""
        import numpy as np
        import torch

        if (
            not isinstance(pixels, torch.Tensor)
            or pixels.shape != (3, SIZE[1], SIZE[0])
            or not pixels.is_floating_point()
            or pixels.device.type != "cpu"
            or not pixels.isfinite().all()
            or pixels.min() < 0
            or pixels.max() > 1
        ):
            return None
        if original_crop is not None or letterbox is not None:
            if (
                not isinstance(original_crop, Image.Image)
                or original_crop.mode != "RGB"
                or not isinstance(letterbox, tuple)
                or len(letterbox) != 4
                or any(type(value) is not int for value in letterbox)
            ):
                return None
            left, top, right, bottom = letterbox
            if not (0 <= left < right <= SIZE[0] and 0 <= top < bottom <= SIZE[1]):
                return None
        with torch.inference_mode():
            mask = self.locator(pixels.to(dtype=torch.float32).unsqueeze(0))
            if (
                not isinstance(mask, torch.Tensor)
                or not mask.is_floating_point()
                or mask.shape != (1, 1, SIZE[1], SIZE[0])
                or not mask.isfinite().all()
            ):
                return None
            y, x = torch.where(mask[0, 0].sigmoid() >= MASK_CONFIDENCE)
            if original_crop is not None:
                in_image = (left <= x) & (x < right) & (top <= y) & (y < bottom)
                x, y = x[in_image], y[in_image]
            if x.numel() < 30:
                return None
            x1, x2 = int(x.min()), int(x.max()) + 1
            y1, y2 = int(y.min()), int(y.max()) + 1
            if x2 - x1 < 6 or y2 - y1 < 5:
                return None
            if original_crop is None:
                glyphs = pixels[:, y1:y2, x1:x2].mul(255).round().to(torch.uint8)
                rgb = glyphs.permute(1, 2, 0).numpy()
            else:
                width, height = original_crop.size
                fit_w, fit_h = right - left, bottom - top
                # Mask coordinates are half-open pixel edges; intersected above before scaling.
                x1 = (x1 - left) * width // fit_w
                y1 = (y1 - top) * height // fit_h
                x2 = ((x2 - left) * width + fit_w - 1) // fit_w
                y2 = ((y2 - top) * height + fit_h - 1) // fit_h
                if x2 - x1 < 6 or y2 - y1 < 5:
                    return None
                rgb = np.asarray(original_crop.crop((x1, y1, x2, y2)))
            bgr = rgb[:, :, ::-1].copy()

        found = self.recognizer.predict(input=fit_glyph(bgr), batch_size=1)
        if not isinstance(found, list) or len(found) != 1:
            return None
        data = getattr(found[0], "json", None)
        data = data.get("res", data) if isinstance(data, dict) else None
        if not isinstance(data, dict):
            return None
        raw = data.get("rec_text")
        confidence = data.get("rec_score")
        if isinstance(confidence, bool):
            return None
        try:
            score = float(confidence)
        except (TypeError, ValueError, OverflowError):
            return None
        if not (OCR_CONFIDENCE <= score <= 1.0) or not isinstance(raw, str):
            return None
        raw = raw.strip()
        if not raw.isascii():
            return None
        display_text = raw.upper()
        return display_text if display_code(display_text) is not None else None


@lru_cache(maxsize=1)
def load_glyph_ocr(glyph_weight: Path, rec_dir: Path) -> GlyphOCR:
    for name in MODEL_FILES:
        if not (rec_dir / name).is_file():
            raise RuntimeError("영문 글자 판독 모델 파일이 배치되지 않았습니다")
    if not glyph_weight.is_file():
        raise RuntimeError("학습된 글자 영역 모델 파일이 배치되지 않았습니다")

    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
    import torch
    from paddleocr import TextRecognition

    # Use Python path I/O for TorchScript to preserve Unicode paths on Windows.
    with glyph_weight.open("rb") as stream:
        locator = torch.jit.load(stream, map_location="cpu").eval()

    def reader(directory: Path):
        return TextRecognition(
            model_name=MODEL_NAME,
            model_dir=str(directory),
            device="cpu",
            cpu_threads=2,
            enable_mkldnn=False,
        )

    if os.name == "nt" and not str(rec_dir.resolve()).isascii():
        # Paddle's Windows static runtime uses narrow C++ file I/O for these files.
        # ponytail: stage once on load; a Unicode temp root needs an ASCII TEMP location.
        with TemporaryDirectory(prefix="ilro-glyph-") as stage:
            directory = Path(stage)
            if not stage.isascii():
                raise RuntimeError("Windows Paddle의 임시 폴더는 ASCII 경로여야 합니다")
            for name in MODEL_FILES:
                shutil.copyfile(rec_dir / name, directory / name)
            recognizer = reader(directory)
    else:
        recognizer = reader(rec_dir)
    return GlyphOCR(locator, recognizer)
