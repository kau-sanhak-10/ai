"""3사 15모델 공식 사용설명서의 오류코드·증상 표로 고객 안내 문장을 만든다.

표(error_codes.csv·symptoms.csv)는 매뉴얼 문장을 그대로 옮긴 것이다(12/15 전사).
고객에게 보여 줄 때만 다음 규칙으로 바꾼다.
- 서비스센터·A/S·☎ 번호·시공업체에 연락하라는 부분은 "사장님께 문의하세요."로 바꾼다.
- 고객이 먼저 해 볼 조치는 그대로 보여 주고, 안 되면 사장님께 문의하라고 끝맺는다.
- 조치가 없는 코드는 "사장님께 문의하세요."로 통일한다.
- 매뉴얼끼리(또는 한 매뉴얼 안에서) 이름이 다르면 "~ 또는 ~일 가능성이 있어요"로 함께 보여 준다.
표에 없는 모델·코드는 None을 돌려준다. 짐작해서 만들지 않는다.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

from app.intake.symptom_rules import _TOPIC_FAIL, _TOPIC_WORKS, _compact

ASK_OWNER = "사장님께 문의하세요."
_DIR = Path(__file__).parent

# 표의 번호(no)별 모델 이름 규칙. 정규화한 모델 이름(대문자, 공백·하이픈·괄호 없음)에 적용한다.
# 매뉴얼은 용량별로 나뉘지 않으므로 같은 줄(시리즈)이면 같은 매뉴얼을 쓴다.
_MODEL_PATTERNS: dict[str, re.Pattern[str]] = {
    "K1": re.compile(r"P10(?:\d{2}HW?)?$"),
    "K2": re.compile(r"L11(?:\d{2}H\w*)?$"),
    "K3": re.compile(r"L20(?:\d{2}H\w*)?$"),
    "K4": re.compile(r"^트윈알파N?(?:\d{2,3}D?H)?$"),
    "K5": re.compile(r"^(?:거꾸로)?IN\d{2}HS$|^거꾸로IN$"),
    "N1": re.compile(r"^NCB353"),
    "N2": re.compile(r"^NCB354"),
    "N3": re.compile(r"^NCB553"),
    "N4": re.compile(r"^NGB553"),
    "N5": re.compile(r"^NGB554"),
    "D1": re.compile(r"^DNB(?:\d{2}S?)?(?:FO|FC)?$"),
    "D2": re.compile(r"^DNC1(?:\d{2}D)?(?:FO|FE|OD)?$"),
    "D3": re.compile(r"^DNC2(?:\d{2}D)?(?:FO|FE|OD)?$"),
    "D4": re.compile(r"^SSPN(?:\d{2}S)?(?:FO|FC|EO|EC)?$"),
    "D5": re.compile(r"^DQC(?:\d{2}N?)?(?:FO|FE|OD)?$"),
}
_MAKER_OF = {"K": "KITURAMI", "N": "KD_NAVIEN", "D": "DAESUNG"}
_MAKER_ALIASES = {
    "KITURAMI": ("귀뚜라미", "KITURAMI"),
    "KD_NAVIEN": ("경동나비엔", "경동", "나비엔", "NAVIEN"),
    "DAESUNG": ("대성쎌틱", "대성", "쎌틱", "셀틱", "DAESUNG", "CELTIC"),
}
# 한 매뉴얼 안에서 이름이 서로 다르게 적힌 곳(전사 메모 근거). 두 이름을 함께 보여 준다.
_EXTRA_NAMES: dict[tuple[str, str], tuple[str, ...]] = {
    # SSP N 20쪽 표는 A5=헛불 스위치 단선, 24·26쪽은 A5 표시 = 난방수 부족(물보충)
    ("D4", "A5"): ("난방수 부족",),
    # NGB554 사용자 편 '저수압 이상(밀폐식)', 설치 편 '저수압(대기 차단식 모델)'
    ("N5", "302"): ("저수압(대기 차단식 모델)",),
}
# 연락처로 보내는 부분: 연락 대상부터 문장 끝까지를 "사장님께 문의하세요."로 바꾼다.
_CONTACT = re.compile(
    r"(?:반드시\s*)?(?:임의\s*조치하지\s*마시고\s*)?(?:가까운\s*)?"
    r"(?:(?P<gas>가스공급처)\s*(?:또는|나)\s*)?"
    r"(?:지역\s*대리점\s*또는\s*)?(?:당사\s*)?"
    r"(?:서비스센터|고객상담센터|A/?S\s*센터|A/?S|시공업자|시공업체|시공자|☎\s*1588-\d{4})"
    r"[^.]*\.?(?:\s*\(1588-\d{4}\))?"
)
# 가스 냄새 항목(배기가스 냄새는 제외)은 그래프의 가스 안전 안내가 맡는다.
_GAS_SMELL = re.compile(r"(?<!배기)가스\s*냄새")
_SOURCE_ORDER = {"boiler": 0, "extra": 1, "controller": 2}


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text).upper()


def ask_owner_text(text: str) -> str:
    """매뉴얼 문장의 연락처 안내를 '사장님께 문의하세요.'로 바꾼다."""

    def repl(m: re.Match[str]) -> str:
        return ("가스공급처나 " if m.group("gas") else "") + "사장님께 문의하세요."

    out = _CONTACT.sub(repl, text).strip()
    out = re.sub(r",\s*사장님께", " 사장님께", out)
    return re.sub(r"\s{2,}", " ", out)


def normalize_code(code: str) -> str:
    """E003·03·E3·Er 03 → '3', E6 46 → '646', a5 → 'A5'. 표와 고객 표기를 같은 키로 맞춘다."""
    key = re.sub(r"[^0-9A-Z]", "", _nfkc(code))
    key = re.sub(r"^(?:ER|E)(?=\d+$)", "", key)
    if key.isdigit():
        return key.lstrip("0") or "0"
    return key


def _maker_key(manufacturer: str | None) -> str | None:
    if not manufacturer:
        return None
    text = _nfkc(manufacturer).replace(" ", "")
    for key, aliases in _MAKER_ALIASES.items():
        if text == key or any(_nfkc(a).replace(" ", "") in text for a in aliases):
            return key
    return "OTHER"


def model_key(model: str | None, manufacturer: str | None = None) -> str | None:
    """모델 이름(띄어쓰기·하이픈·대소문자·에코/ECO·앞 제조사·끝 '가스보일러' 무시)을 표 번호로."""
    if not model:
        return None
    text = _nfkc(model)
    text = text.replace("에코", "ECO").replace("–", "-").replace("−", "-")
    for aliases in _MAKER_ALIASES.values():
        for alias in sorted(aliases, key=len, reverse=True):
            text = text.replace(_nfkc(alias), "")
    text = re.sub(r"(?:가스)?보일러$", "", text.strip())
    text = re.sub(r"[\s\-_()/\[\]]", "", text)
    text = re.sub(r"(?:LNG|LPG)$", "", text)
    # 제품 줄 이름 앞부분(트윈알파ECO·거꾸로ECO콘덴싱·거꾸로NEW콘덴싱 등)은 시리즈 패턴만 남긴다.
    text = re.sub(r"^(?:트윈알파ECO|거꾸로ECO콘덴싱|거꾸로NEW콘덴싱|NEW콘덴싱|ECO콘덴싱)", "", text)
    matches = [no for no, pattern in _MODEL_PATTERNS.items() if pattern.search(text)]
    if len(matches) != 1:
        return None
    no = matches[0]
    maker = _maker_key(manufacturer)
    if maker is not None and maker != _MAKER_OF[no[0]]:
        return None
    return no


@dataclass(frozen=True)
class GuideReference:
    sourceFile: str
    pdfPage: str
    printedPage: str


@dataclass(frozen=True)
class Guide:
    no: str
    model: str
    text: str
    references: tuple[GuideReference, ...] = field(default_factory=tuple)
    # 이미 보낸 안내를 가려낼 때 쓰는 단위. 오류코드는 안내 하나, 증상은 항목별 묶음이다.
    sections: tuple[tuple[str, ...], ...] = ()
    # 오류코드 안내의 첫 줄에 보인 코드(E003·03처럼 표기만 다른 코드도 같은 안내로 본다)
    code: str = ""
    # sections와 같은 순서로, 묶음마다 근거가 된 설명서 쪽
    section_refs: tuple[tuple[GuideReference, ...], ...] = ()


def _sent(lines: tuple[str, ...], code: str, sent: list[str]) -> bool:
    """이 묶음을 이미 보냈는지. 코드 표기(E003·03)만 다른 안내도 보낸 것으로 본다."""
    head, *body = lines
    pattern = re.escape(head)
    if code:
        pattern = pattern.replace(re.escape(code), r"\S+", 1)
    found = re.compile(pattern)
    return any(found.search(text) and all(b in text for b in body) for text in sent)


def without_sent(guide: Guide, sent: list[str]) -> Guide | None:
    """앞서 보낸 덕구 답변에 이미 있는 묶음은 빼고, 새로 해당하는 묶음만 남긴다."""
    if not guide.sections:
        return guide
    fresh = [lines for lines in guide.sections if not _sent(lines, guide.code, sent)]
    if not fresh:
        return None
    if len(fresh) == len(guide.sections):
        return guide
    lines = [line for section in fresh for line in section]
    has_steps = not guide.code or any(line.startswith("- ") for line in lines)
    references = guide.references
    if len(guide.section_refs) == len(guide.sections):
        # 남은 묶음의 근거 쪽만 남긴다(뺀 묶음의 설명서를 출처로 보이지 않게).
        kept = set(fresh)
        refs = [
            ref
            for section, section_refs in zip(guide.sections, guide.section_refs, strict=True)
            if section in kept
            for ref in section_refs
        ]
        references = tuple(dict.fromkeys(refs))
    return replace(
        guide,
        text=_finish(lines, has_steps),
        references=references,
        sections=tuple(fresh),
        section_refs=(),
    )


def _read(name: str) -> list[dict[str, str]]:
    with (_DIR / name).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _source_kind(row: dict[str, str]) -> str:
    note = row.get("note", "")
    file = row["source_file"]
    if "ctr" in file.lower() or file.startswith(("NR-",)) or "controller" in file.lower():
        return "controller"
    if "원래 트윈알파 줄" in note or file == "twinalpha.pdf":
        return "extra"
    return "boiler"


@lru_cache(maxsize=1)
def _error_rows() -> dict[tuple[str, str], list[dict[str, str]]]:
    grouped: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in _read("error_codes.csv"):
        grouped.setdefault((row["no"], normalize_code(row["error_code"])), []).append(row)
    for rows in grouped.values():
        rows.sort(key=lambda r: _SOURCE_ORDER[_source_kind(r)])
    return grouped


@lru_cache(maxsize=1)
def _symptom_rows() -> dict[str, list[dict[str, str]]]:
    grouped: dict[str, list[dict[str, str]]] = {}
    for row in _read("symptoms.csv"):
        grouped.setdefault(row["no"], []).append(row)
    return grouped


def _steps(text: str) -> list[str]:
    parts: list[str] = []
    for piece in (p.strip() for p in text.split(" / ")):
        if not piece:
            continue
        # 'ON / OFF'처럼 문장 가운데 빗금은 단계 구분이 아니다.
        if parts and re.match(r"OFF\b", piece):
            parts[-1] = f"{parts[-1]}/{piece}"
        else:
            parts.append(piece)
    return [ask_owner_text(p) for p in parts]


def _finish(lines: list[str], has_steps: bool) -> str:
    body = "\n".join(lines)
    if body.rstrip().endswith(ASK_OWNER):
        return body
    tail = f"그래도 안 되면 {ASK_OWNER}" if has_steps else ASK_OWNER
    return f"{body}\n{tail}" if body else tail


def _refs(rows: list[dict[str, str]]) -> tuple[GuideReference, ...]:
    seen: dict[tuple[str, str], GuideReference] = {}
    for r in rows:
        seen.setdefault(
            (r["source_file"], r["pdf_page"]),
            GuideReference(r["source_file"], r["pdf_page"], r["printed_page"]),
        )
    return tuple(seen.values())


def error_code_guide(manufacturer: str | None, model: str | None, code: str | None) -> Guide | None:
    """모델·오류코드가 표에 있으면 이름·뜻·고객 조치를 안내 문장으로 만든다."""
    no = model_key(model, manufacturer)
    if no is None or not code:
        return None
    key = normalize_code(code)
    rows = _error_rows().get((no, key))
    if not rows:
        return None
    names: list[str] = []
    for name in [r["error_name"].strip() for r in rows] + list(_EXTRA_NAMES.get((no, key), ())):
        if name and name not in names:
            names.append(name)
    shown_code = code.strip()
    meaning = next((ask_owner_text(r["meaning"]) for r in rows if r["meaning"].strip()), "")
    action_row = next((r for r in rows if r["self_action"].strip()), None)
    steps = _steps(action_row["self_action"]) if action_row else []
    # 연락 안내만 있는 단계는 따로 보여 주지 않고 마지막 한 줄로 모은다.
    steps = [s for s in steps if s != ASK_OWNER]
    if len(names) > 1:
        quoted = " 또는 ".join(f"'{n}'" for n in names)
        head = f"설명서를 보면 {shown_code} 표시는 {quoted}일 가능성이 있어요."
    elif names:
        head = f"설명서를 보면 {shown_code} 표시는 '{names[0]}' 오류예요."
    else:
        head = f"설명서에 {shown_code} 표시 안내가 있어요."
    lines = [head]
    if meaning:
        lines.append(" ".join(m.strip() for m in meaning.split(" / ")))
    if steps:
        lines.append("먼저 이렇게 해 보세요.")
        lines.extend(f"- {s}" for s in steps)
    return Guide(
        no=no,
        model=rows[0]["model"],
        text=_finish(lines, bool(steps)),
        references=_refs(rows),
        sections=(tuple(lines),),
        code=shown_code,
        section_refs=(_refs(rows),),
    )


# 고객 증상 → 설명서 '고장 신고 전 확인사항' 표의 항목 묶음
_SYMPTOM_TOPICS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "난방",
        re.compile(r"난방|방이|바닥|따뜻|따듯|뜨겁지|차가|추워|춥"),
        re.compile(r"난방|방이|뜨겁지"),
    ),
    ("온수", re.compile(r"온수|뜨거운\s*물|더운\s*물|찬\s*물|샤워"), re.compile(r"온수")),
    # '전원이 들어와 있는데도 방이 따뜻하지 않아요'는 난방 항목이다. 전원이 안 들어오는 행만 쓴다.
    (
        "전원",
        re.compile(r"전원|안\s*켜|켜지지|꺼져|불이\s*안"),
        re.compile(r"전원이?\s*(?:안\s*들어|들어오지\s*않)"),
    ),
    ("소음", re.compile(r"소음|소리|시끄"), re.compile(r"소음|소리")),
    (
        "가동",
        # '가동 중 소음'처럼 돌고 있다는 말은 가동 고장이 아니다.
        re.compile(r"(?:작동|가동)(?!\s*중)|안\s*돌|점화|불이\s*안\s*붙"),
        re.compile(r"가동|점화|작동하지"),
    ),
    ("배기가스", re.compile(r"배기\s*가스|매연|메스꺼|어지러"), re.compile(r"배기가스")),
)


def _works_only(topic: str, compact: str) -> bool:
    """'온수는 잘 나오는데'처럼 정상이라고만 말한 부분(고장이라고는 안 함)."""
    works, fails = _TOPIC_WORKS.get(topic), _TOPIC_FAIL.get(topic)
    return bool(works and works.search(compact)) and not (fails and fails.search(compact))


def symptom_guide(manufacturer: str | None, model: str | None, symptom: str | None) -> Guide | None:
    """증상이 표의 항목과 맞으면 설명서의 확인할 것·조치를 모아 안내한다.

    가스 냄새는 안전 안내가 따로 있으므로 쓰지 않는다.
    """
    no = model_key(model, manufacturer)
    if no is None or not symptom:
        return None
    compact = _compact(symptom)
    topics = [
        (name, table)
        for name, said, table in _SYMPTOM_TOPICS
        if said.search(symptom) and not _works_only(name, compact)
    ]
    if any(name in {"난방", "온수"} for name, _ in topics):
        # '난방이 작동 안 해요'처럼 난방·온수를 말했으면 '가동 안 됨' 묶음까지 붙이지 않는다.
        topics = [(name, table) for name, table in topics if name != "가동"]
    if not topics:
        return None
    rows = _symptom_rows().get(no, [])
    lines: list[str] = []
    sections: list[tuple[str, ...]] = []
    section_refs: list[tuple[GuideReference, ...]] = []
    used: list[dict[str, str]] = []
    for _name, table in topics:
        matched = [
            r for r in rows if table.search(r["symptom"]) and not _GAS_SMELL.search(r["symptom"])
        ]
        if not matched:
            continue
        used.extend(matched)
        items: list[str] = []
        for r in matched:
            action = " ".join(_steps(r["self_action"]))
            check = " ".join(c.strip() for c in r["check"].split(" / ") if c.strip())
            item = " → ".join(p for p in (check, action) if p)
            if item and item not in items:
                items.append(item)
        if items:
            section = (
                f"설명서의 '{matched[0]['symptom'].strip()}' 항목에서 먼저 확인해 보세요.",
                *(f"- {i}" for i in items),
            )
            if section not in sections:
                sections.append(section)
                section_refs.append(_refs(matched))
                lines.extend(section)
    if not lines:
        return None
    return Guide(
        no=no,
        model=used[0]["model"],
        text=_finish(lines, True),
        references=_refs(used),
        sections=tuple(sections),
        section_refs=tuple(section_refs),
    )
