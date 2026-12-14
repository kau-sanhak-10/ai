import re
from functools import lru_cache


@lru_cache(maxsize=2)
def isolated_recognizer(weights):
    from paddleocr import TextRecognition

    return TextRecognition(
        model_name="korean_PP-OCRv5_mobile_rec",
        model_dir=str(weights),
        device="cpu",
        cpu_threads=1,
        enable_mkldnn=False,
    ).predict


def recognize_two_views(reader, crop, min_score=0.85, *, recognizer=None, terminal=None):
    import numpy as np
    from PIL import Image

    from app.intake.vision_rules import probability

    from .families import normalize
    from .reader import _recognize_crops

    rec = (
        recognizer
        if recognizer is not None
        else getattr(getattr(reader, "paddlex_pipeline", None), "text_rec_model", None)
    )
    if not callable(rec) or min(crop.size) < 6:
        return None
    enlarged = crop.resize(
        (round(1.25 * crop.width), round(1.25 * crop.height)), Image.Resampling.BICUBIC
    )
    inputs = [np.asarray(im)[:, :, ::-1].copy() for im in (crop, enlarged)]
    output = []
    for hit in _recognize_crops(rec, inputs):
        data = hit.json
        if not isinstance(data, dict):
            return None
        data = data.get("res", data)
        if not isinstance(data, dict):
            return None
        raw, confidence = data.get("rec_text"), data.get("rec_score")
        if not isinstance(raw, str) or not probability(confidence) or confidence < min_score:
            return None
        raw = raw.strip()
        if not re.fullmatch(
            r"(?=.*[A-Za-z가-힣])(?=.*\d)[A-Za-z0-9가-힣][A-Za-z0-9가-힣+(). /_-]{1,59}", raw
        ):
            return None
        output.append((raw, confidence))
    if len(output) != 2:
        return None
    if normalize(output[0][0]) != normalize(output[1][0]):
        hit = terminal((crop, enlarged), output) if terminal is not None else None
        return None if hit is None else (hit[0], min(row[1] for row in output))
    return output[0][0], min(row[1] for row in output)
