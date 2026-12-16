from collections import Counter
from contextvars import ContextVar

_STRONG_BOILER_OR_METER = {
    "boiler_body",
    "boiler_controller",
    "boiler_nameplate",
    "gas_meter",
    "water_meter",
}

_V10_CLASSES = {"hvac", "boiler_controller", "boiler_body"}


def _select(
    original, devices, displays, inside, counts, *, recover_conflict=False, disambiguate=None
):
    strong = [d["class"] for d in original if d["score"] >= 0.5]
    blockers = _STRONG_BOILER_OR_METER.intersection(strong)
    conflict = (
        recover_conflict
        and blockers == {"boiler_body"}
        and strong.count("boiler_body") == 1
        and "ac_remote" not in strong
    )
    # A button can be mistaken for the whole controller in a close-up.
    fragment = None
    if (
        recover_conflict
        and blockers == {"boiler_controller"}
        and strong.count("boiler_controller") == 1
        and "ac_remote" not in strong
    ):
        panel = next(d for d in original if d["class"] == "boiler_controller" and d["score"] >= 0.5)
        x, y, u, v = panel["bbox"]
        if panel["score"] < 0.75 and (u - x) * (v - y) < 0.10:
            fragment = panel["bbox"]
    if (blockers and not conflict and fragment is None) or strong.count("ac_remote") > 1:
        counts["generic_guard"] += 1
        return original
    counts["considered"] += 1
    found = devices()
    if len(found) != 1 or found[0]["class"] != "boiler_controller":
        counts["no_unique_controller"] += 1
        return original
    nested = [d for d in displays() if d["class"] == "display" and d["score"] >= 0.5]
    if (
        len(nested) == 2
        and disambiguate
        and not conflict
        and fragment is None
        and all(inside(row["bbox"], found[0]["bbox"]) for row in nested)
    ):
        chosen = disambiguate(nested)
        if chosen is not None:
            counts["learned_display_disambiguated"] += 1
            nested = [chosen]
    if len(nested) != 1 or not inside(nested[0]["bbox"], found[0]["bbox"]):
        counts["no_unique_nested_display"] += 1
        return original
    if fragment is not None:
        # One stronger enclosure must surround both the button and a disjoint display.
        screen = nested[0]["bbox"]
        ctrl = found[0]
        if (
            ctrl["score"] < 0.85
            or not inside(fragment, ctrl["bbox"])
            or not any(fragment[i] >= screen[i + 2] or screen[i] >= fragment[i + 2] for i in (0, 1))
        ):
            return original
        original = [d for d in original if d["class"] != "boiler_controller"]
    if conflict:
        body = next(
            d["bbox"] for d in original if d["class"] == "boiler_body" and d["score"] >= 0.5
        )
        ctrl = found[0]["bbox"]
        if not any(body[i] >= ctrl[i + 2] or ctrl[i] >= body[i + 2] for i in (0, 1)):
            counts["overlapping_holders"] += 1
            return original
        counts["conflict_routed"] += 1
        return (
            [d for d in original if d["class"] not in {"boiler_body", "display"}] + found + nested
        )
    counts["routed"] += 1
    return [d for d in original if d["class"] not in {"ac_remote", "display"}] + found + nested


class _ResolvedDetections:
    def __init__(self, rows):
        self.rows = rows


def install_controller_route(
    vision,
    controller_weights,
    display_weights,
    *,
    recover_conflict=False,
    nms_iou=None,
    display_disambiguation=None,
    partial_words=None,
):
    """Install after test startup and timing wrappers. Returns cumulative route counts."""

    from . import load_detector

    controller = vision.controller = load_detector(controller_weights)
    classes = {vision.CLASS_ALIASES.get(name, name) for name in controller.names.values()}
    if controller.task != "detect" or classes not in (_V10_CLASSES, _V10_CLASSES | {"display"}):
        raise ValueError(
            "controller reader requires object detection weights with the three device classes"
        )
    display = vision.load_display_locator(display_weights)
    independent = load_detector(display_disambiguation) if display_disambiguation else None
    if independent and (
        independent.task != "detect"
        or set(independent.names.values()) not in ({"display"}, {"LCD display"})
    ):
        raise ValueError("display corroboration requires a single learned display class")
    original_extract, original_detections = vision.extract_pixels, vision._detections
    original_displays = vision._display_detections
    selected_display = ContextVar("locally_verified_display", default=None)
    counts = Counter()
    partial = None
    if partial_words:
        from .partial_lcd import build

        partial = build(vision, *partial_words, display, counts)
    nms = {} if nms_iou is None else {"iou": nms_iou}

    def extract(image, detector, reader, remaining, *args, **kwargs):
        primary_classes = set()

        def devices():
            remaining()
            output = controller.predict(
                source=image, conf=0.5, imgsz=384, device="cpu", verbose=False, **nms
            )[0]
            # Leave the separately trained display gate fixed when comparing controller weights.
            return [d for d in original_detections(output, *image.size) if d["class"] != "display"]

        def displays():
            remaining()
            return original_displays(image, display)

        def disambiguate(proposals):
            if (
                not vision._same_panel(proposals[0]["bbox"], proposals[1]["bbox"])
                or (remaining() or 0.0) < 4.0
            ):
                return None
            counts["learned_display_probe"] += 1
            candidates = original_displays(image, independent)
            remaining()
            if len(candidates) != 1 or candidates[0]["class"] != "display":
                return None
            # Keep stock geometry for the fault reader. New weights only corroborate one candidate.
            matches = [
                row for row in proposals if vision._same_panel(row["bbox"], candidates[0]["bbox"])
            ]
            if len(matches) == 1:
                selected_display.set((image, matches[0]))
                return matches[0]
            return None

        class ControllerDetector:
            def predict(self, **request):
                output = detector.predict(**request)[0]
                primary = original_detections(output, *image.size)
                del output
                primary_classes.update(row["class"] for row in primary if row["score"] >= 0.50)
                return [
                    _ResolvedDetections(
                        _select(
                            primary,
                            devices,
                            displays,
                            vision._inside,
                            counts,
                            recover_conflict=recover_conflict,
                            disambiguate=disambiguate if independent else None,
                        )
                    )
                ]

        token = selected_display.set(None)
        try:
            result = original_extract(
                image, ControllerDetector(), reader, remaining, *args, **kwargs
            )
            if (
                partial
                and result["photo_type"] == "UNKNOWN"
                and not result["error_code"]
                and not primary_classes & (_STRONG_BOILER_OR_METER | {"ac_remote"})
                and len(args) >= 4
            ) and (code := partial(image, reader, remaining, args[1], args[3])):
                return {
                    **result,
                    "photo_type": "CONTROLLER",
                    "error_code": code,
                    "display_text": code,
                    "guidance": None,
                }
            return result
        finally:
            selected_display.reset(token)

    def resolved_display(image, locator):
        current = selected_display.get()
        if current is not None and image is current[0]:
            return [current[1]]
        return original_displays(image, locator)

    def detections(output, width, height):
        return (
            output.rows
            if isinstance(output, _ResolvedDetections)
            else original_detections(output, width, height)
        )

    vision.extract_pixels = extract
    vision._detections = detections
    if independent:
        vision._display_detections = resolved_display
    return counts
