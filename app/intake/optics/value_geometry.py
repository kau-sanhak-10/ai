import cv2
import numpy as np
import torch
from PIL import Image, ImageOps

SIZE = (192, 40)


def ordered_unit_quad(points):
    """Validate normalized TL, TR, BR, BL, including corner identity."""
    points = np.asarray(points, dtype=np.float32)
    if (
        points.shape != (4, 2)
        or not np.isfinite(points).all()
        or np.any(points < 0)
        or np.any(points > 1)
    ):
        return False
    tl, tr, br, bl = points
    return (
        min(tr[0] - tl[0], br[0] - bl[0]) > max(abs(bl[0] - tl[0]), abs(br[0] - tr[0]))
        and bl[1] > tl[1]
        and br[1] > tr[1]
        and cv2.isContourConvex(points)
        and cv2.contourArea(points, oriented=True) > 0
    )


def rectified_row(image, quad, *, precision=False):
    """Return the padded rectified row and the homography from source pixels."""
    try:
        points = np.asarray(quad, dtype=np.float32)
    except (TypeError, ValueError, OverflowError):
        return None
    if points.shape != (4, 2) or not np.isfinite(points).all():
        return None
    if np.any(points < -1) or np.any(points > np.array(image.size) + 1):
        return None
    if not cv2.isContourConvex(points) or cv2.contourArea(points, oriented=True) <= 0:
        return None
    tl, tr, br, bl = points
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    if not 7 <= height <= 200 or not 2 <= width / height <= 36 or tr[0] <= tl[0] or bl[1] <= tl[1]:
        return None
    scale = min(2, max(1, 24 / height), 1200 / width)
    w, h = round(width * scale), round(height * scale)
    px, py = (round(0.42 * h), round(0.26 * h)) if precision else (round(0.28 * h), round(0.09 * h))
    dst = np.float32([[px, py], [px + w - 1, py], [px + w - 1, py + h - 1], [px, py + h - 1]])
    transform = cv2.getPerspectiveTransform(points, dst)
    pixels = cv2.warpPerspective(
        np.asarray(image.convert("RGB")),
        transform,
        (w + 2 * px, h + 2 * py),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return Image.fromarray(pixels), transform


def tensorize(image):
    chip = ImageOps.autocontrast(image.convert("L")).resize(SIZE, Image.Resampling.BILINEAR)
    return torch.from_numpy(np.array(chip))[None].float().div_(255)


def value_crop(net, rectified, *, bounds=None, native_edge=None):
    """Estimate the value span from pixels, retaining a small margin for glyph strokes."""
    if bounds is None:
        with torch.inference_mode():
            bounds = net(tensorize(rectified)[None])
    if bounds.shape == (1, 8):
        corners = bounds[0].numpy().reshape(4, 2)
        if not ordered_unit_quad(corners):
            return None
        w, h = rectified.size
        pixels = np.float32(corners * [w, h])
        tl, tr, br, bl = pixels
        width = round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
        height = round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
        if (
            min(width, height) < 2
            or not 0.12 <= width / w <= 0.88
            or not 0.25 <= height / h <= 1.25
        ):
            return None
        # A small padding in output space preserves strokes at the learned edges.
        pad = max(1, round(0.06 * height))
        dst = np.float32(
            [
                [pad, pad],
                [pad + width - 1, pad],
                [pad + width - 1, pad + height - 1],
                [pad, pad + height - 1],
            ]
        )
        transform = cv2.getPerspectiveTransform(pixels, dst)
        if native_edge is not None:
            source, source_to_row = native_edge
            return native_edge_crop(
                source, rectified.size, source_to_row, transform, width + 2 * pad, height + 2 * pad
            )
        return Image.fromarray(
            cv2.warpPerspective(
                np.asarray(rectified),
                transform,
                (width + 2 * pad, height + 2 * pad),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )
        )
    if bounds.shape not in ((1, 2), (1, 4)):
        return None
    left, right, *vertical = map(float, bounds[0])
    top, bottom = vertical or (0.0, 1.0)
    if not (
        0 <= left < right <= 1
        and 0.12 <= right - left <= 0.88
        and 0 <= top < bottom <= 1
        and bottom - top >= 0.25
    ):
        return None
    w, h = rectified.size
    margin = 0.10 * h
    return rectified.crop(
        (
            max(0, int(left * w - 0.12 * h)),
            max(0, int(top * h - margin)),
            min(w, round(right * w + 0.22 * h)),
            min(h, round(bottom * h + margin)),
        )
    )


def native_edge_crop(source, row_size, source_to_row, row_to_value, width, height):
    """Keep the learned left/baseline and extend the right only into observed row pixels."""
    combined = row_to_value @ source_to_row
    inverses = (np.linalg.inv(row_to_value), np.linalg.inv(combined))
    sizes = (row_size, source.size)
    # At most two glyph heights; never reach beyond either original, even to fill margins.
    for extended in range(width + 2 * height, width, -1):
        footprint = np.float32(
            [[[0, 0], [extended - 1, 0], [extended - 1, height - 1], [0, height - 1]]]
        )
        if all(
            (points := cv2.perspectiveTransform(footprint, m)[0]).min() >= 1
            and np.all(points <= np.asarray(size) - 2)
            for m, size in zip(inverses, sizes, strict=True)
        ):
            return Image.fromarray(
                cv2.warpPerspective(
                    np.asarray(source.convert("RGB")),
                    combined,
                    (extended, height),
                    flags=cv2.INTER_LINEAR,
                )
            )
    return None
