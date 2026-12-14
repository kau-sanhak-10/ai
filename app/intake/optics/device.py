import numpy as np
import torch
from PIL import Image, ImageOps

CLASSES = ("hvac", "boiler_controller", "boiler_body")


def full(im):
    padded = ImageOps.pad(im, (SIZE, SIZE), method=Image.Resampling.BILINEAR, color=(127, 127, 127))
    return torch.from_numpy(np.array(padded)).permute(2, 0, 1)


def iou(a, b):
    def area(r):
        return (r[2] - r[0]) * (r[3] - r[1])

    overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return overlap / (area(a) + area(b) - overlap)


SIZE = 160


def rect(box, width, height):
    a, b, c, d = box
    if not (0 <= a < c <= 1 and 0 <= b < d <= 1):
        raise ValueError("invalid device box")
    dx, dy = 0.07 * (c - a), 0.07 * (d - b)
    return (
        max(0, int((a - dx) * width)),
        max(0, int((b - dy) * height)),
        min(width, int(np.ceil((c + dx) * width))),
        min(height, int(np.ceil((d + dy) * height))),
    )


def pixels(image, box):
    area = image.crop(rect(box, *image.size))
    if min(area.size) < 12:
        raise ValueError("device below review size")
    result = ImageOps.pad(
        area.convert("RGB"), (SIZE, SIZE), method=Image.Resampling.BILINEAR, color=(127, 127, 127)
    )
    return torch.from_numpy(np.array(result)).permute(2, 0, 1)
