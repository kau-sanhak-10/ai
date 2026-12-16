from collections import Counter
from functools import wraps

from .families import family_for, normalize, table


def one_letter_diff(first, second):
    a, b = normalize(first), normalize(second)
    return len(a) == len(b) and sum(x != y for x, y in zip(a, b, strict=True)) == 1


def install_scope_output(vision, *, native_recheck=False, native_recognition=None):
    """Limit only the published PHOTO model observation, after existing OCR checks."""

    catalog = {row["supported_family"]: row["manufacturer"] for row in table()}
    families = list(catalog)
    if len(families) != 15 or len({normalize(name) for name in families}) != 15:
        raise ValueError("expected 15 distinct supported model families")
    counts = Counter()
    original = vision.photo_observations
    if native_recheck:
        from .value_span import isolated_recognizer, recognize_two_views

        initial = vision._bounded_nameplate
        alternative = isolated_recognizer(native_recognition) if native_recognition else None

        @wraps(initial)
        def bounded(
            image,
            row_box,
            reader,
            known_plate,
            value_reader=None,
            row_outline=None,
            *,
            caption_box=None,
            remaining=None,
        ):
            result = initial(
                image,
                row_box,
                reader,
                known_plate,
                value_reader,
                row_outline,
                caption_box=caption_box,
                remaining=remaining,
            )
            raw = result.get("model") if result else None
            # The initial paired path already required an exact caption plus independent
            # nameplate context whenever the generic detector did not give a plate.
            if (
                not raw
                or result["photo_type"] != "NAMEPLATE"
                or not caption_box
                or value_reader is not None
                or row_outline is not None
                or remaining is None
                or family_for(normalize(raw), families)
                or (remaining() or 0.0) < 2.0
            ):
                return result
            counts["native_recheck_considered"] += 1
            row = tuple(round(n * p) for n, p in zip(image.size * 2, row_box, strict=True))
            checked = recognize_two_views(reader, image.crop(row), recognizer=alternative)
            remaining()
            if (
                not checked
                or not family_for(normalize(checked[0]), families)
                or not one_letter_diff(raw, checked[0])
            ):
                return result
            counts["native_recheck_verified"] += 1
            return {**result, "model": checked[0]}

        vision._bounded_nameplate = bounded

    @wraps(original)
    def limited(result, photo_id):
        if getattr(vision, "caption_value_reader", None) and result.get("model"):
            family = family_for(normalize(result["model"]), families)
            if family and result["photo_type"] in {"NAMEPLATE", "BODY"}:
                maker = catalog[family]
                if result.get("manufacturer") not in (None, maker):
                    result = {**result, "model": None}
                else:
                    result = {**result, "manufacturer": maker}
                    if (result.get("guidance") or {}).get("target") == "LABEL":
                        result["guidance"] = None
        observation = original(result, photo_id)
        for index, item in enumerate(observation.observations):
            if item.fieldKey != "model" or item.source != "PHOTO" or not item.value:
                continue
            if family_for(normalize(item.value), families):
                counts["accepted"] += 1
                return observation
            counts["rejected"] += 1
            observations = observation.observations.copy()
            observations[index] = item.model_copy(
                update={"value": None, "unconfirmedReason": "PHOTO_UNREADABLE"}
            )
            return observation.model_copy(update={"observations": observations})
        return observation

    vision.photo_observations = limited
    return counts
