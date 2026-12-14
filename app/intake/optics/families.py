import csv
import re
import unicodedata
from pathlib import Path


def table():
    with Path(__file__).with_name("scope.csv").open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def normalize(text):
    norm = (
        unicodedata.normalize("NFKC", text)
        .upper()
        .translate(str.maketrans({"–": "-", "−": "-", "—": "-"}))
    )
    return re.sub(r"\s+", "", norm)


def family_for(text, families):
    # Actual inscriptions match their families without changing the photographed literal.
    inscriptions = {
        "L11-20HFN": ("트윈알파에코L11-20HFN",),
        "L20-15HFN": ("거꾸로ECO콘덴싱L20-15HFN",),
        "In-20HS": ("거꾸로IN-20HS",),
        "P10-14HW": ("거꾸로NEW콘덴싱P10-14HW",),
        "NCB553": ("NCB553-2SE/22KQ",),
        "NCB353": ("NCB353-18K-LNG", "NCB353-22K-LNG"),
    }
    variants = []
    for family in families:
        key = normalize(family)
        if (
            (
                text == key
                or text in inscriptions.get(family, ())
                or (
                    family.startswith(("NCB", "NGB"))
                    and re.fullmatch(
                        re.escape(key) + r"-\d{2}[A-Z]{1,3}(?:/\d{2}[A-Z]{1,3})?", text
                    )
                )
            )
            or family.endswith(" FO")
            and (
                text in {key + "LNG", key + "LPG"}
                or (
                    family.startswith("SSP N-")
                    and text
                    in {
                        key.replace("-", ""),
                        key.replace("-", "") + "LNG",
                        key.replace("-", "") + "LPG",
                    }
                )
            )
        ):
            variants.append(family)
    return variants[0] if len(variants) == 1 else None
