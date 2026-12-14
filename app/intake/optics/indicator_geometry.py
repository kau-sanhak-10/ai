import json
import math
from collections import defaultdict
from statistics import median

import numpy as np
import torch
from PIL import Image

ROLES = {"운전": "operation", "점검": "inspection"}


def anchors(tokens):
    found = defaultdict(list)
    for t in tokens:
        word = "".join(t["text"].split())
        if word in ROLES and t["complete"] and t["score"] >= 0.85:
            a, b, c, d = t["bbox"]
            if 0 <= a < c <= 1 and 0 <= b < d <= 1:
                found[ROLES[word]].append((a, b, c, d))
    return {role: boxes[0] for role, boxes in found.items() if len(boxes) == 1}


def center_size(box):
    a, b, c, d = box
    return (a + c) / 2, (b + d) / 2, c - a, d - b


def relative_pair(labels):
    x, y, w, h = center_size(labels["operation"])
    u, v, k, j = center_size(labels["inspection"])
    return (u - x) / ((w + k) / 2), abs(y - v) / ((h + j) / 2)


def calibration(rows):
    source = defaultdict(lambda: defaultdict(list))
    for row in rows:
        labels = anchors(row["tokens"])
        if labels.keys() != set(ROLES.values()):
            continue
        marks = [m for m in row["marks"] if m["role"] in labels]
        if not marks:
            continue
        source["layout"][row["group"]].append(relative_pair(labels))
        for mark in marks:
            x, y, w, h = center_size(labels[mark["role"]])
            u, v, k, j = center_size(mark["box"])
            source[mark["role"]][row["group"]].append(((u - x) / w, (v - y) / h, k / w, j / h))
    if set(source) != {"layout", *ROLES.values()} or min(map(len, source.values())) < 2:
        raise ValueError("need at least two source groups per layout/role")
    pooled = {
        role: [tuple(map(median, zip(*values, strict=True))) for values in by_group.values()]
        for role, by_group in source.items()
    }
    return {
        "groups": {role: sorted(by_group) for role, by_group in source.items()},
        **{role: tuple(map(median, zip(*values, strict=True))) for role, values in pooled.items()},
        "spacing": [
            min(v[0] for v in pooled["layout"]) * 0.85,
            max(v[0] for v in pooled["layout"]) * 1.15,
        ],
        "tilt_max": max(v[1] for v in pooled["layout"]) + 0.30,
    }


@torch.inference_mode()
def inspect_lamps(image, tokens, model, geometry, *, controller=None):
    labels = anchors(tokens)
    if labels.keys() != set(ROLES.values()):
        return {"decision": "no_distinct_labels"}
    gap, tilt = relative_pair(labels)
    if not (
        geometry["spacing"][0] <= gap <= geometry["spacing"][1] and tilt <= geometry["tilt_max"]
    ):
        return {"decision": "layout_mismatch", "spacing": gap, "tilt": tilt}
    boxes = {}
    for role, word in labels.items():
        x, y, w, h = center_size(word)
        dx, dy, dw, dh = geometry[role]
        box = (
            x + (dx - dw / 2) * w,
            y + (dy - dh / 2) * h,
            x + (dx + dw / 2) * w,
            y + (dy + dh / 2) * h,
        )
        if box[3] >= word[1] or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
            return {"decision": "lamp_not_separate_from_print"}
        if controller:
            a, b, c, d = controller
            if not (
                a <= box[0] < box[2] <= c
                and b <= box[1] < word[3] <= d
                and a <= word[0] < word[2] <= c
            ):
                return {"decision": "outside_controller"}
        boxes[role] = box
    if boxes["operation"][2] >= boxes["inspection"][0]:
        return {"decision": "overlapping_lamps"}
    roles = ("operation", "inspection")
    try:
        pixels = torch.stack([pixel_tile(image, boxes[k]) for k in roles]).float() / 255.0
    except ValueError:
        return {"decision": "insufficient_pixels", "boxes": boxes}
    # A clipped LED core appears white; the colour model can prefer its red
    # reflection in the adjacent, unlit window. Require a separate red halo.
    operation, inspection = pixels
    red, green, blue = inspection
    white = (inspection.amin(0) >= 0.90).float().mean()
    halo = (red > 0.75) & (green < 0.40) & (blue < 0.75)
    saturated_inspection = (
        0.10 <= white < 0.45
        and halo.float().mean() >= 0.10
        and (operation.amin(0) > 0.40).float().mean() < 0.05
    )
    probabilities = dict(zip(roles, model(pixels).sigmoid().tolist(), strict=True))
    contradiction = probabilities["operation"] >= 0.90 and probabilities["inspection"] <= 0.10
    return dict(
        decision="contradiction" if contradiction else "no_contradiction",
        boxes=boxes,
        probabilities=probabilities,
        saturated_inspection=bool(saturated_inspection),
    )


def load_artifact(folder):
    anchors_path = folder / "training_anchors.json"
    geometry = calibration(json.loads(anchors_path.read_text(encoding="utf-8")))
    with (folder / "lamp_v34.pt").open("rb") as stream:
        model = torch.jit.load(stream, map_location="cpu").eval()
    return model, geometry


def pixel_tile(image, bbox):
    a, b, c, d = bbox
    width, height = image.size
    if not (0 <= a < c <= 1 and 0 <= b < d <= 1):
        raise ValueError("invalid normalized lamp coordinates")
    dx, dy = (c - a) * width, (d - b) * height
    if dx < 4 or dy < 3:
        raise ValueError("lamp too small to score")
    bound = (
        math.floor(a * width - 0.25 * dx),
        math.floor(b * height - 0.65 * dy),
        math.ceil(c * width + 0.25 * dx),
        math.ceil(d * height + 0.65 * dy),
    )
    if bound[0] < 0 or bound[1] < 0 or bound[2] > width or bound[3] > height:
        raise ValueError("lamp contrast context is cut off")
    crop = image.crop(bound)
    return torch.from_numpy(np.array(crop.resize((40, 24), Image.Resampling.BILINEAR))).permute(
        2, 0, 1
    )


def project(screen, signature):
    a, b, c, d = screen
    return [o + p * s for p, o, s in zip(signature, (a, b) * 2, (c - a, d - b) * 2, strict=True)]
