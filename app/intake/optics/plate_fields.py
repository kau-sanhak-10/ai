import re
from collections import Counter
from contextvars import ContextVar

from .value_span import recognize_two_views


def boiler_context(vision, tokens):
    from app.intake.vision_rules import known_makers
    from app.intake.vision_text import BOILER_WORDS, PLATE_WORDS, SPEC_UNITS

    text = " ".join(t["text"] for t in tokens)
    compact = re.sub(r"\s+", "", text).upper()
    makers = known_makers(text)
    verdict = vision.classify([], tokens)[1]
    return (len(makers) <= 1 and verdict == "NAMEPLATE") or (
        len(makers) == 1
        and verdict == "BODY"
        and BOILER_WORDS.search(text)
        and sum(word in compact for word in PLATE_WORDS) >= 3
        and sum(bool(re.search(pattern, text, re.I)) for pattern in SPEC_UNITS) >= 2
    )


def heating_spec_context(vision, tokens):
    """A gas space-heating and hot-water table, not simply a family-like model code."""
    from app.intake.vision_rules import known_makers
    from app.intake.vision_text import SPEC_UNITS

    text = " ".join(row["text"] for row in tokens)
    if vision.classify([], tokens)[1] != "UNKNOWN" or len(known_makers(text)) > 1:
        return False
    # Independently printed fuel, flue, space heating and hot-water specifications.
    patterns = (
        r"사용가스(?:명)?",
        r"급배기(?:방식)?",
        r"난방(?:최고|출력|열효율)",
        r"온수(?:공급능력|열효율|출력)",
    )
    matches = [
        [row for row in tokens if re.search(rx, re.sub(r"\s+", "", row["text"]))] for rx in patterns
    ]
    if not all(matches) or sum(bool(re.search(rx, text, re.I)) for rx in SPEC_UNITS) < 3:
        return False
    return (
        max(row["bbox"][3] for bucket in matches for row in bucket)
        - min(row["bbox"][1] for bucket in matches for row in bucket)
        >= 0.35
    )


def separate_near_meter(rows, panels):
    from app.intake.vision_rules import bbox_valid

    strong = [row for row in rows if row["score"] >= 0.50]
    blockers = [
        row
        for row in strong
        if row["class"]
        in {
            "water_meter",
            "gas_meter",
            "ac_remote",
            "boiler_body",
            "boiler_nameplate",
            "boiler_controller",
        }
    ]
    if len(blockers) != 1 or blockers[0]["class"] != "water_meter":
        return None
    choices = panels()
    if len(choices) != 1 or choices[0]["class"] != "boiler_nameplate":
        return None
    meter, box = blockers[0]["bbox"], choices[0]["bbox"]
    if not bbox_valid(meter) or not bbox_valid(box):
        return None
    ml, mt, mr, mb = meter
    x_min, t, r, b = box
    intersection = max(0, min(mr, r) - max(ml, x_min)) * max(0, min(mb, b) - max(mt, t))
    return box if intersection <= 0.01 * min((mr - ml) * (mb - mt), (r - x_min) * (b - t)) else None


def field_boxes(vision, rows):
    from app.intake.vision_rules import bbox_valid

    classes = {"model_field", "model_caption", "model_value"}
    if len(rows) < 3 or len(rows) > 6 or any(not bbox_valid(r["bbox"]) for r in rows):
        return None
    kept = {}
    for name in classes:
        same = sorted((r for r in rows if r["class"] == name), key=lambda r: -r["score"])
        if not same:
            return None
        head, *others = [r["bbox"] for r in same]
        if any(not vision._same_panel(head, r) for r in others):
            return None
        kept[name] = head
    whole, caption, value = (kept[k] for k in ("model_field", "model_caption", "model_value"))
    if not all(vision._inside(part, whole, margin=0.018) for part in (caption, value)):
        return None
    a, b, c, d = caption
    x, y, u, v = value
    if x < c - 0.025 or abs((y + v - b - d) / 2) > max(v - y, d - b):
        return None
    return caption, value


def supplemental_pair(vision, size, titles, values):
    from app.intake.vision_rules import bbox_valid

    caption = [row for row in titles if row["class"] == "model_caption"]
    value = [row for row in values if row["class"] == "model_value"]
    if len(caption) != 1 or len(value) != 1:
        return None
    rows = caption + value
    if any(not bbox_valid(row["bbox"]) for row in rows):
        return None
    pair = vision._nameplate_pair(rows, size)
    if pair is None:
        return None
    left, right = pair
    return (
        pair
        if left[2] <= right[0]
        and abs(left[1] + left[3] - right[1] - right[3])
        <= min(left[3] - left[1], right[3] - right[1])
        else None
    )


def independent_panel_header(vision, tokens, pair, window_height):
    from app.intake.vision_rules import known_makers

    if vision.classify([], tokens)[1] not in {"BODY", "NAMEPLATE"}:
        return False
    top = min(box[1] for box in pair)
    bottom = max(box[3] for box in pair)
    centers = [
        ((row["bbox"][1] + row["bbox"][3]) * window_height / 2, row["text"]) for row in tokens
    ]
    makers = known_makers(" ".join(text for _, text in centers))
    return (
        len(makers) == 1
        and known_makers(" ".join(text for y, text in centers if y < top)) == makers
        and any(
            y > bottom and re.search(r"가스(?:온수|난방|콘덴싱)?보일러", re.sub(r"\s+", "", text))
            for y, text in centers
        )
    )


def optical_suffix(text):
    if not isinstance(text, str):
        return None
    parts = re.split("[:：]", text)
    if len(parts) != 2 or not re.fullmatch(r"[^\d]{2,18}", parts[0].strip()):
        return None
    value = parts[1].strip()
    return (
        value
        if re.fullmatch(
            r"(?=.*[A-Za-z가-힣])(?=.*[0-9])[A-Za-z0-9가-힣][A-Za-z0-9가-힣 ./()+_-]{3,59}", value
        )
        else None
    )


def install_plate_fields(
    vision,
    path=None,
    *,
    visual_caption=None,
    merged_span=None,
    value_ocr=None,
    native_edge=False,
    tight_panel=False,
    native_caption=None,
    early_heating_specs=False,
    disjoint_meter_plate=False,
    supplemental_caption=None,
    reuse_panel_context=False,
    supplemental_context_ocr=None,
    attached_fascia=None,
):
    import numpy as np

    from app.intake.vision_rules import MODEL_LABEL, probability

    from . import load_detector

    if (
        bool(path) == bool(visual_caption)
        or (merged_span and not visual_caption)
        or (value_ocr and not merged_span)
        or (native_edge and not merged_span)
        or ((tight_panel or native_caption) and not path)
        or ((early_heating_specs or reuse_panel_context) and not (tight_panel and native_caption))
        or (supplemental_context_ocr and not supplemental_caption)
        or (attached_fascia and not (path and disjoint_meter_plate))
        or ((disjoint_meter_plate or supplemental_caption) and not (path and native_caption))
    ):
        raise ValueError("select one learned verification path")
    alternate_rec = None
    if visual_caption or native_caption:
        import torch

        from .caption import SIZE, THRESHOLD, prepare

        with (visual_caption or native_caption).open("rb") as f:
            classifier = torch.jit.load(f, map_location="cpu").eval()
        with torch.inference_mode():
            sample = classifier(torch.zeros(1, 1, SIZE[1], SIZE[0]))
        if sample.shape != (1,) or not sample.isfinite().all():
            raise ValueError("visual caption verifier requires one finite logit")
    if visual_caption:
        import cv2
        from paddlex.inference.pipelines.components.common.crop_image_regions import CropByPolys

        from .caption_lookup import ocr_polygons
        from .families import normalize

        native_crop = CropByPolys(det_box_type="quad")
        if merged_span:
            from .families import family_for, table
            from .value_geometry import ordered_unit_quad, rectified_row, tensorize, value_crop

            families = [r["supported_family"] for r in table()]
            with merged_span.open("rb") as f:
                span = torch.jit.load(f, map_location="cpu").eval()
            if value_ocr:
                from .value_span import isolated_recognizer

                alternate_rec = isolated_recognizer(value_ocr)

    def load_fields(weights):
        model = load_detector(weights)
        if model.task != "detect" or set(model.names.values()) != {
            "model_field",
            "model_caption",
            "model_value",
        }:
            raise ValueError("expected the three-class trained nameplate detector")
        return model

    detector = load_fields(path) if path else None
    supplemental = load_fields(supplemental_caption) if supplemental_caption else None
    state = ContextVar("v96_native_plate_fields", default=None)
    old_pixels, old_tokens, old_panel = (
        vision.extract_pixels,
        vision._ocr_tokens,
        vision._bounded_panel,
    )
    counts = Counter()
    read_attached = None
    if attached_fascia:
        from .attached_fascia import attached_fascia_reader

        read_attached = attached_fascia_reader(vision, attached_fascia)
    if disjoint_meter_plate or supplemental:
        from app.intake.vision_rules import known_makers

        from .families import family_for as matched_family
        from .families import normalize as normalized
        from .families import table as scope_table

        scope_families = [row["supported_family"] for row in scope_table()]

    def panel(image, box, reader, **kwargs):
        local = state.get()
        if local and local["image"] is image:
            local["panels"][tuple(box)] = kwargs.get("row_locator")
            remaining = kwargs.get("remaining")
            if (
                early_heating_specs
                and kwargs.get("value_reader") is None
                and not kwargs.get("known_plate")
                and remaining is not None
                and (remaining() or 0.0) >= 8.0
            ):
                physical = crop(image, box)
                # The fast path only makes sense when context can actually be reduced.
                matched = native_boxes(physical) if max(physical.size) > 768 else None
                if matched is not None:
                    counts["early_geometry"] += 1
                    # Reject on the two small optical fields first; context OCR must not slow
                    # photos whose caption or literal did not pass the fast path anyway.
                    value = verify_native(physical, matched, reader, remaining)
                    # ponytail: only single identifiers use the extra downscaled context;
                    # compound identifiers need the existing full-resolution path.
                    if (
                        value
                        and not (reuse_panel_context and "/" in value)
                        and (remaining() or 0.0) >= 4.0
                    ):
                        context = physical.copy()
                        context.thumbnail((768, 768))
                        usable = [
                            row
                            for row in vision._ocr_tokens(context, reader)
                            if row["complete"] and row["score"] >= 0.85
                        ]
                        labels = [
                            row
                            for row in usable
                            if not any(
                                vision._nameplate_overlap(row["bbox"], part) for part in matched
                            )
                        ]
                        if heating_spec_context(vision, labels):
                            counts["early_heating_context"] += 1
                            counts["early_verified"] += 1
                            result = vision.extract_with_text([], labels)
                            return {
                                **result,
                                "photo_type": "NAMEPLATE",
                                "model": value,
                                "guidance": None,
                            }
                        if reuse_panel_context and boiler_context(vision, labels):
                            printed = vision.extract_with_text([], usable)
                            if printed["photo_type"] == "NAMEPLATE" and printed["model"] == value:
                                counts["reused_downscaled_context_verified"] += 1
                                return {**printed, "guidance": None}
            if reuse_panel_context and remaining is not None and kwargs.get("value_reader") is None:

                def recover(chip, tokens):
                    if (remaining() or 0.0) < 4.0:
                        return None
                    usable = [t for t in tokens if t["complete"] and t["score"] >= 0.85]
                    if (
                        supplemental_context_ocr
                        and getattr(vision, "caption_value_reader", None)
                        and (remaining() or 0.0) >= 7.0
                    ):
                        # The panel, independently cropped header and value must agree.
                        printed = [normalized(t["text"]) for t in usable if t["score"] >= 0.9]
                        if any(s.startswith("모델") for s in printed):
                            header = vision.extract_with_text([], usable)
                            if header["manufacturer"] and header["photo_type"] not in {
                                "CONTROLLER",
                                "NOT_BOILER",
                            }:
                                verified = verify_supplement(chip, header, reader, remaining)
                                if verified is not header:
                                    name = normalized(verified["model"])
                                    if (
                                        "모델" + name in printed or "모델명:" + name in printed
                                    ) and (
                                        not header["model"] or normalized(header["model"]) == name
                                    ):
                                        return verified
                    if max(chip.size) > 768:
                        return None
                    if not boiler_context(vision, usable):
                        return None
                    original = vision.extract_with_text([], usable)
                    if original["photo_type"] != "NAMEPLATE" or original["model"]:
                        return None
                    matched = native_boxes(chip)
                    if matched is None:
                        return None
                    counts["reused_panel_geometry"] += 1
                    value = verify_native(chip, matched, reader, remaining)
                    if not value or "/" in value:
                        return None
                    counts["reused_panel_verified"] += 1
                    return {**original, "model": value, "error_code": None, "guidance": None}

                kwargs["recover_panel"] = recover
        result = old_panel(image, box, reader, **kwargs)
        if (
            result is None
            and supplemental_context_ocr
            and local
            and local["image"] is image
            and remaining is not None
            and (remaining() or 0.0) >= 7.0
            and kwargs.get("value_reader") is None
        ):
            # The pair determines OCR throughput only. Full-image and optical
            # evidence still gate the value.
            pair = locate_supplement(crop(image, box))
            if pair:
                local["supplemental_hint"] = (tuple(box), pair)
                counts["supplemental_batch_hint"] += 1
        return result

    def tokens(image, reader):
        local = state.get()
        if local and local["image"] is image:
            if visual_caption:
                found, local["quads"] = ocr_polygons(old_tokens, image, reader)
            else:
                read = supplemental_context_ocr if local.get("supplemental_hint") else old_tokens
                found = read(image, reader)
            local["tokens"] = found
            return found
        return old_tokens(image, reader)

    def crop(image, box):
        return image.crop(tuple(round(a * n) for a, n in zip(box, image.size * 2, strict=True)))

    def loose(box, margin):
        a, b, c, d = box
        w, h = c - a, d - b
        return (
            max(0, a - margin * w),
            max(0, b - margin * h),
            min(1, c + margin * w),
            min(1, d + margin * h),
        )

    def native_proposals(physical, model):
        results = model.predict(
            source=physical, conf=0.50, imgsz=512, device="cpu", max_det=8, verbose=False
        )
        return vision._detections(results[0], *physical.size)

    def native_boxes(physical):
        return field_boxes(vision, native_proposals(physical, detector))

    def verify_native(physical, matched, reader, remaining):
        rec = getattr(getattr(reader, "paddlex_pipeline", None), "text_rec_model", None)
        if not callable(rec) or (remaining() or 0.0) < 1.7:
            return None
        caption, value = matched
        crops = [
            np.asarray(crop(physical, loose(caption, x)).convert("RGB"))[:, :, ::-1].copy()
            for x in (0.0, 0.08)
        ]
        read = [hit.json for hit in vision._recognize_crops(rec, crops)]
        words = [r.get("res", r) for r in read if isinstance(r, dict)]
        optical_caption = any(
            isinstance(r, dict)
            and probability(r.get("rec_score"))
            and r["rec_score"] >= 0.85
            and isinstance(r.get("rec_text"), str)
            and MODEL_LABEL.fullmatch(r["rec_text"].strip())
            for r in words
        )
        if not optical_caption:
            chips = (
                [prepare(physical, loose(caption, x)) for x in (0.0, 0.08)]
                if native_caption
                else []
            )
            if not chips or any(chip is None for chip in chips):
                counts["caption_unreadable"] += 1
                return None
            with torch.inference_mode():
                scores = classifier(torch.stack(chips)).sigmoid()
            if not bool((scores >= THRESHOLD).all()):
                counts["native_caption_rejected"] += 1
                return None
            counts["native_visual_caption_verified"] += 1
        counts["caption_verified"] += 1
        if (remaining() or 0.0) < 1.0:
            return None
        read = recognize_two_views(reader, crop(physical, loose(value, 0.06)))
        remaining()
        counts["value_verified" if read else "value_unreadable"] += 1
        return read[0] if read else None

    def locate_supplement(physical):
        values = native_proposals(physical, detector)
        if sum(row["class"] == "model_value" for row in values) != 1:
            return None
        return supplemental_pair(
            vision, physical.size, native_proposals(physical, supplemental), values
        )

    def verify_supplement(physical, original, reader, remaining, pair=None):
        pair = pair or locate_supplement(physical)
        if pair is None:
            return original
        counts["supplemental_pair"] += 1
        value = verify_native(physical, pair, reader, remaining)
        if (
            not value
            or not matched_family(normalized(value), scope_families)
            or (remaining() or 0.0) < 4.0
        ):
            return original
        height = min(1.0, max(box[3] for box in pair) + 4 * max(box[3] - box[1] for box in pair))
        context = crop(physical, (0.0, 0.0, 1.0, height))
        context.thumbnail((768, 768))
        read = supplemental_context_ocr or vision._ocr_tokens
        rows = [row for row in read(context, reader) if row["complete"] and row["score"] >= 0.85]
        remaining()
        if not independent_panel_header(vision, rows, pair, height):
            counts["supplemental_header_rejected"] += 1
            return original
        proven = vision.extract_with_text([], rows)
        if (
            not proven["manufacturer"]
            or (original["manufacturer"] and original["manufacturer"] != proven["manufacturer"])
            or (proven["model"] and normalized(proven["model"]) != normalized(value))
        ):
            return original
        counts["supplemental_verified"] += 1
        return {
            **original,
            "manufacturer": proven["manufacturer"],
            "model": value,
            "photo_type": "NAMEPLATE",
            "error_code": None,
            "guidance": None,
        }

    def merged_values(image, reader, box, caption, value, local, usable):
        # Three independent observations must agree: the learned caption in its own pixels,
        # an actual rendered separator on the paired line, and two scaled recognitions.
        def project(part):
            a, b, c, d = box
            return [
                a + (c - a) * part[0],
                b + (d - b) * part[1],
                a + (c - a) * part[2],
                b + (d - b) * part[3],
            ]

        regions = [project(part) for part in (caption, value)]
        pool = [
            (item, optical_suffix(item["text"]))
            for item in usable
            if id(item) in local["quads"]
            and all(vision._nameplate_overlap(item["bbox"], r) for r in regions)
        ]
        pool = [(item, suffix) for item, suffix in pool if suffix]
        if len(pool) != 1:
            counts["merged_row_not_unique"] += 1
            return None
        ((item, target),) = pool
        quad = local["quads"][id(item)]
        if np.shape(quad) != (4, 2) or not np.isfinite(quad).all():
            return None
        (chip,) = native_crop(np.asarray(image)[..., ::-1].copy(), [np.float32(quad)])
        if min(chip.shape[:2]) < 4:
            return None
        rec = getattr(getattr(reader, "paddlex_pipeline", None), "text_rec_model", None)
        if not callable(rec):
            return None
        stretched = cv2.resize(chip, None, fx=1.25, fy=1.25, interpolation=cv2.INTER_CUBIC)
        reads = [hit.json for hit in vision._recognize_crops(rec, [chip, stretched])]
        reads = [r.get("res", r) for r in reads if isinstance(r, dict)]
        if len(reads) != 2 or not all(
            isinstance(r, dict)
            and probability(r.get("rec_score"))
            and r["rec_score"] >= 0.85
            and (part := optical_suffix(r.get("rec_text")))
            and normalize(part) == normalize(target)
            for r in reads
        ):
            counts["merged_value_disagrees"] += 1
            return None
        counts["merged_value_verified"] += 1
        return target

    def unseparated_value(image, reader, box, local, usable, remaining):
        matches = []
        for item in usable:
            merged = normalize(item["text"])
            # The visible Korean model-name label has three glyphs, even if OCR misspells one.
            if (
                not re.fullmatch(r"[가-힣]{3}[가-힣A-Z0-9./()+_-]{4,59}", merged)
                or not family_for(merged[3:], families)
                or id(item) not in local["quads"]
                or not vision._inside(item["bbox"], box)
            ):
                continue
            matches.append((item, merged[3:]))
        if len(matches) != 1:
            counts["unseparated_row_not_unique"] += 1
            return None
        item, target = matches[0]
        row = rectified_row(image, local["quads"][id(item)], precision=True)
        if row is None:
            return None
        photo, source_to_row = row
        with torch.inference_mode():
            bounds = span(tensorize(photo)[None])
        if bounds.shape != (1, 8) or not ordered_unit_quad(bounds[0].numpy().reshape(4, 2)):
            counts["unseparated_no_span"] += 1
            return None
        end = float(min(bounds[0, 0], bounds[0, 6]))
        chips = [prepare(photo, (0.0, 0.0, w, 1.0)) for w in (end * 0.96, end)]
        if any(chip is None for chip in chips):
            return None
        with torch.inference_mode():
            scores = classifier(torch.stack(chips)).sigmoid()
        if not bool((scores >= THRESHOLD).all()):
            counts["unseparated_caption_reject"] += 1
            return None
        counts["unseparated_caption_verified"] += 1
        if (remaining() or 0.0) < 1.5:
            return None
        value = value_crop(
            span, photo, bounds=bounds, native_edge=(image, source_to_row) if native_edge else None
        )
        if value is None:
            if native_edge:
                counts["unseparated_native_edge_unusable"] += 1
            return None
        if native_edge:
            counts["unseparated_native_edge_used"] += 1
        read = recognize_two_views(reader, value, recognizer=alternate_rec)
        remaining()
        if not read or normalize(read[0]) != target:
            counts["unseparated_value_disagrees"] += 1
            return None
        counts["unseparated_value_verified"] += 1
        return read[0]

    def pixels(image, source_detector, reader, remaining, *args, **kwargs):
        local = dict(image=image, panels={}, tokens=[])
        loc = kwargs.get("nameplate_locator")
        original_detector = source_detector

        class ObservedDetector:
            def predict(self, **request):
                output = original_detector.predict(**request)
                if request.get("source") is image:
                    local["generic"] = vision._detections(output[0], *image.size)
                return output

        old = state.set(local)
        try:
            original = old_pixels(
                image,
                ObservedDetector()
                if (disjoint_meter_plate and loc) or read_attached
                else source_detector,
                reader,
                remaining,
                *args,
                **kwargs,
            )
        finally:
            state.reset(old)
        # The core reports strong negative-only detections as UNKNOWN when the object
        # is unconfirmed.
        if (
            disjoint_meter_plate
            and loc
            and original["photo_type"] in {"UNKNOWN", "NOT_BOILER"}
            and kwargs.get("nameplate_value_reader") is None
            and (remaining() or 0.0) >= 8.0
        ):

            def meter_panels():
                counts["meter_panel_probe"] += 1
                return vision._nameplate_detections(image, loc)

            box = separate_near_meter(local.get("generic", []), meter_panels)
            if box:
                counts["meter_separate_panel"] += 1
                # The original meter remains untouched. Read only the independently located plate.
                physical = crop(image, loose(box, 0.07))
                matched = native_boxes(physical)
                value = verify_native(physical, matched, reader, remaining) if matched else None
                if (
                    value
                    and matched_family(normalized(value), scope_families)
                    and (remaining() or 0.0) >= 4.0
                ):
                    context = crop(image, box)
                    context.thumbnail((768, 768))
                    labels = [
                        row
                        for row in vision._ocr_tokens(context, reader)
                        if row["complete"] and row["score"] >= 0.85
                    ]
                    genuine = vision.extract_with_text([], labels)
                    if (
                        genuine["photo_type"] == "NAMEPLATE"
                        and len(known_makers(" ".join(row["text"] for row in labels))) == 1
                    ) and (
                        not genuine["model"] or normalized(genuine["model"]) == normalized(value)
                    ):
                        counts["meter_separate_verified"] += 1
                        return {**genuine, "model": value, "error_code": None, "guidance": None}
                    counts["meter_separate_unproven"] += 1
        if (
            read_attached
            and original["photo_type"] == "UNKNOWN"
            and "generic" in local
            and not any(original.get(key) for key in ("model", "controller_model", "error_code"))
            and kwargs.get("nameplate_value_reader") is None
            and not (len(args) >= 7 and args[6] is not None)
            and (remaining() or 0.0) >= 8.0
        ):
            strong = [r for r in local["generic"] if r["score"] >= 0.50]
            unsafe = {"gas_meter", "water_meter", "ac_remote", "boiler_controller"}
            if (
                not any(r["class"] in unsafe for r in strong)
                and len([r for r in strong if r["class"] in {"boiler_body", "boiler_nameplate"}])
                <= 1
                and not vision.NEGATIVE.search(
                    " ".join(
                        r["text"] for r in local["tokens"] if r["complete"] and r["score"] >= 0.85
                    )
                )
            ):
                counts["attached_fascia_considered"] += 1
                value = read_attached(image, reader, remaining)
                if value:
                    counts["attached_fascia_confirmed"] += 1
                    return {
                        **original,
                        "photo_type": "NAMEPLATE",
                        "model": value,
                        "note": None,
                        "guidance": None,
                    }
        if (
            original["model"]
            or original["photo_type"] not in {"BODY", "NAMEPLATE"}
            or kwargs.get("nameplate_value_reader") is not None
            or len(args) >= 7
            and args[6] is not None
        ):
            return original
        supports = local["panels"]
        usable = [t for t in local["tokens"] if t["complete"] and t["score"] >= 0.85]
        if len(supports) != 1 or (remaining() or 0.0) < 2.0:
            return original
        box, row_locator = next(iter(supports.items()))
        if not boiler_context(vision, usable):
            if supplemental and (remaining() or 0.0) >= 7.0:
                hinted_box, pair = local.get("supplemental_hint", (None, None))
                return verify_supplement(
                    crop(image, box),
                    original,
                    reader,
                    remaining,
                    pair if hinted_box == box else None,
                )
            return original
        counts["eligible_panel"] += 1
        if visual_caption:
            if row_locator is None:
                return original
            physical = crop(image, box)
            pair = vision._nameplate_pair(
                vision._nameplate_detections(physical, row_locator, inner_row=True), physical.size
            )
            if not pair:
                counts["no_stock_pair"] += 1
                value = (
                    unseparated_value(image, reader, box, local, usable, remaining)
                    if merged_span
                    else None
                )
                return {**original, "model": value} if value else original
            caption, value = pair
            chips = [prepare(physical, loose(caption, extra)) for extra in (0.0, 0.08)]
            if any(chip is None for chip in chips):
                return original
            with torch.inference_mode():
                scores = classifier(torch.stack(chips)).sigmoid()
            if not bool((scores >= THRESHOLD).all()):
                counts["visual_caption_reject"] += 1
                return original
            counts["visual_caption_verified"] += 1
            if (remaining() or 0.0) < 1.0:
                return original
            merged = merged_values(image, reader, box, caption, value, local, usable)
            remaining()
            return {**original, "model": merged} if merged else original
        physical = crop(image, box if tight_panel else loose(box, 0.07))
        matched = native_boxes(physical)
        if not matched:
            counts["no_unique_field"] += 1
            return original
        counts["located_field"] += 1
        value = verify_native(physical, matched, reader, remaining)
        return {**original, "model": value} if value else original

    vision._bounded_panel = panel
    vision._ocr_tokens = tokens
    vision.extract_pixels = pixels
    return counts
