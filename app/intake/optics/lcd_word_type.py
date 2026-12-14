import re

import numpy as np
import torch
from PIL import Image, ImageOps

WORD = re.compile(r"(?:[A-Z]*[0-9])+[A-Z]*", re.I)


def word_class(word):
    clean = re.sub(r"[\s-]+", "", word or "")
    if not WORD.fullmatch(clean):
        return None
    return int(not clean.isdecimal())


def encoding(im):
    gray = im.convert("L")
    x = gray.resize((24, 24))
    # Canonical dark ink on gray background; support illuminated digits and nonemissive LCD.
    border = sorted(
        [x.getpixel((i, j)) for i in range(24) for j in range(24) if i in (0, 23) or j in (0, 23)]
    )
    levels = sorted(x.tobytes())
    lo, hi = levels[30], levels[-31]
    if border[len(border) // 2] < (lo + hi) / 2:
        gray = ImageOps.invert(gray)
    return prepare(gray)


def prepare(im):
    gray = ImageOps.autocontrast(im.convert("L"), cutoff=2)
    ink = ImageOps.invert(gray)
    scaled = ImageOps.contain(ink, (25, 25), Image.Resampling.BICUBIC)
    tile = Image.new("L", (32, 32))
    tile.paste(scaled, ((32 - scaled.width) // 2, (32 - scaled.height) // 2))
    return torch.from_numpy(np.asarray(tile).copy())[None].float() / 255
