import numpy as np
import torch
from PIL import Image, ImageOps

THRESHOLD = 0.90

SIZE = (80, 24)


def prepare(image, box):
    x1, y1, x2, y2 = box
    assert 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1
    # Rectangles are in the same EXIF-corrected photographic coordinate frame as the app.
    px = tuple(round(x * n) for x, n in zip(box, image.size * 2, strict=True))
    if min(px[2] - px[0], px[3] - px[1]) < 4:
        return None
    chip = ImageOps.autocontrast(image.crop(px).convert("L")).resize(
        SIZE, Image.Resampling.BILINEAR
    )
    return torch.from_numpy(np.array(chip))[None].float().div_(255)
