import math


def stacked(boxes):
    if len(boxes) != 2:
        return False
    a, b = boxes
    if any(
        not (
            0 <= x_min < r <= 1
            and 0 <= t < u <= 1
            and 0.02 <= r - x_min <= 0.55
            and 0.065 <= u - t <= 0.42
        )
        for x_min, t, r, u in boxes
    ):
        return False
    return 0.006 <= b[1] - a[3] <= 0.38 and min(a[2], b[2]) - max(a[0], b[0]) >= 0.55 * min(
        a[2] - a[0], b[2] - b[0]
    )


def overlap(a, b):
    i = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return i / min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))


def crop_bank(crop, box, padding):
    import numpy as np

    a, b, c, d = box
    px, py = (c - a) * padding, (d - b) * padding
    return np.asarray(
        crop.crop(
            (
                max(0, math.floor(a - px)),
                max(0, math.floor(b - py)),
                min(crop.width, math.ceil(c + px)),
                min(crop.height, math.ceil(d + py)),
            )
        )
    )
