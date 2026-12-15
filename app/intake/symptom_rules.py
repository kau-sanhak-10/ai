"""진단 없이, 고객이 구체적인 상태를 설명했는지만 판단한다."""

import re

# 대상 이름만 언급한 문의와 관찰한 상태를 구별한다. 임의의 단어 사이를
# 무제한 연결하지 않고 조사·상태 수식어 뒤에 실제 상태가 오는 경우만 인정한다.
_TARGET_STATE = re.compile(
    r"(?:온수|따뜻한물|뜨거운물|더운물|난방|방바닥|바닥|전원|점화|차단기|압력)"
    r"(?:이|가|은|는|도|만|쪽|상태|에서|의)*"
    r"(?:전혀|계속|자꾸|갑자기|아예|잘|가끔|너무|거의|완전히|제대로|정상적으로)*"
    r"(?:안(?:나[오와옴옵온]|돼|되|된|됩|됨|켜|들어|붙|돌|올라|내려)|"
    r"(?:나오|켜지|들어오|작동하|점화되|올라가|내려가)지않|"
    r"불작동|불량|불규칙|불충분|먹통|끊|차갑|차가워|미지근|뜨겁|약해|약함|낮아|낮음|높아|높음|떨어|멈|꺼)"
)
# 방을 언급한 것만으로는 증상을 확정하지 않고, 따뜻해지지 않는 상태까지 요구한다.
_ROOM_TEMPERATURE = re.compile(
    r"(?:방|실내|난방|방바닥|바닥)"
    r"(?:이|가|은|는|도|만|쪽|상태|에서|의)*"
    r"(?:전혀|계속|자꾸|갑자기|아예|잘|가끔|너무|거의|완전히|제대로|정상적으로)*"
    r"(?:안따뜻(?:해|하)|따뜻(?:해지|하)지않)"
)
# 화면 미표시는 관찰 가능한 증상이지만 전원 고장으로 단정하지 않는다.
# 켜지-/꺼지-의 활용형까지 읽어 뒤의 부정·불확실성 표현을 검사한다.
_DISPLAY_STATE = re.compile(
    r"(?:화면|표시창|디스플레이|액정)"
    r"(?:이|가|은|는|도|만|쪽|상태|에서|의|에)*"
    r"(?:전혀|계속|자꾸|갑자기|아예|잘|가끔|거의|완전히|제대로|아무것도)*"
    r"(?:안(?:나[오와옴옵온]|보[이여임입]|켜(?:졌|진|질|짐|지|져)?|들어|떠)|"
    r"(?:나오|보이|켜지|들어오|표시되|뜨)지않|불작동|먹통|꺼(?:졌|진|질|짐|지|져))"
)
_OBSERVABLE = re.compile(
    r"(?:누수|물샘|누전|동파|과열|가스냄새|타는냄새|탄내)$|"
    r"(?:누수|소음|진동|냄새|연기|불꽃)(?:이|가|는|은|도|만)?"
    r"(?:나|남|있|심|발생|보)|"
    r"물(?:이|가)?(?:새(?:요|어|는|고)|샘(?=$|이|가|은|는|인))|"
    r"보일러(?:가|는|도)?(?:안켜|켜지지않)|"
    r"(?:차가운|미지근한)물(?:이|만|도|가)?나|"
    r"(?:에러|오류)(?:코드)?(?:가|이|는)?(?:[a-z]?\d+|표시|떠|발생)"
)
# 고장 상태를 찾았어도 바로 뒤에서 부정하거나 모른다고 하면 확인 근거가 아니다.
_UNASSERTED_STATE = re.compile(
    r"^(?:(?:이|가|은|는|도)?아[니닌님닙]|"
    r"(?:는|다는|라는|한|하는|된|되는|인)?(?:것|건|게|증상|상태|문제)"
    r"(?:이|가|은|는|도)?(?:아[니닌님닙]|없)|"
    r"(?:인|는|한)?지(?:는|도)?(?:잘)?(?:모르|몰라))"
)

# ponytail: only explicit current reports bypass the model; ambiguous phrasing uses Bedrock.
GAS_LEAK_REASON = "POSSIBLE_GAS_LEAK"
_GAS_REPORT = re.compile(
    r"(?:지금|갑자기)?"
    r"(?:(?:보일러(?:가?있는곳|주변|근처)?|집|집안|실내)에서)?"
    r"(?:지금|갑자기)?"
    r"(?:가스냄새(?:가|는|도)?(?:좀|조금|많이|계속|강하게|심하게|너무|자꾸)*"
    r"(?:나요|납니다|나는것같아요|나고있어요|나고있습니다|나는데.*|나서.+)|"
    r"가스(?:가)?(?:새요|샙니다|새는것같아요|누출되는것같아요))"
)
_GAS_CONNECTIVE = re.compile(r"(?:고|는데|지만|며|면서|다가)\s+|\s+(?:그리고|그런데|하지만)\s+")
_GAS_QUOTED = re.compile(
    r""" "[^"\n]*" | '[^'\n]*' | “[^”\n]*” | ‘[^’\n]*’ | 「[^」\n]*」 | 『[^』\n]*』 """, re.X
)
_GAS_CURRENT_DENIAL = re.compile(
    r"(?:는데|지만|며|고|[,，])(?:지금|현재|이제)(?:은|는)?"
    r"(?P<smell>(?:가스)?냄새(?:가|는)?)?"
    r"(?:안나요|안납니다|나지않아요|나지않습니다|없어요|없습니다)$"
)
_GAS_SUBJECT = re.compile(r"가스(?:냄새|(?:가)?새)")
_OTHER_OBSERVATION_SUBJECT = re.compile(
    r"(?:경보음|알림음|소리|소음|온수|냉수|물|연기|불꽃)(?:이|가|은|는|도|만)"
)


def reports_possible_gas_leak(value: str) -> bool:
    # Mask paired quotes before splitting; keep an adjacent, unquoted report.
    for sentence, end in re.findall(
        r"([^.!?。！？;；\n]+)([.!?。！？;；\n]?)", _GAS_QUOTED.sub("※", value)
    ):
        compact = re.sub(r"\s+", "", sentence)
        if denial := _GAS_CURRENT_DENIAL.search(compact):
            # A named denial of the smell wins; an implicit denial refers to the latest subject.
            since_gas = _GAS_SUBJECT.split(compact[: denial.start()])[-1]
            if denial["smell"] or not _OTHER_OBSERVATION_SUBJECT.search(since_gas):
                continue
        for clause, comma in re.findall(r"([^,，]+)([,，]?)", sentence):
            if (not comma and end in {"?", "？"}) or any(
                mark in clause for mark in "\"'“”‘’「」『』"
            ):
                continue
            if _GAS_REPORT.fullmatch(re.sub(r"\s+", "", clause)) or any(
                _GAS_REPORT.fullmatch(re.sub(r"\s+", "", clause[m.end() :]))
                for m in _GAS_CONNECTIVE.finditer(clause)
            ):
                return True
    return False


def heating_complaint(value: str) -> bool:
    """난방 불편만 말한 경우. 온수 등 다른 증상이나 부정·정정이 붙으면 합치지 않는다."""
    compact = re.sub(r"\s+", "", value).rstrip(".!?。！？")
    return bool(
        re.fullmatch(
            r"(?:집안?|방안?|거실|실내)(?:이|가|은|는)?(?:좀|조금|너무|계속|많이)?"
            r"(?:추워요?|춥네요|추운데요?|추워졌어요|춥습니다|춥다)|"
            r"(?:(?:방|실내|방바닥|바닥|난방)(?:이|가|은|는)?(?:잘|전혀|제대로)?"
            r"(?:안따뜻해|따뜻해지지않아|안따뜻해져|안따뜻해지|따뜻하지않아)|"
            r"난방(?:이|은|만)?(?:잘|전혀|제대로)?(?:안돼|안되|안됩|안됨|불량|불작동))"
            r"(?:요|네요|니다|는(?:거|것)같(?:아요|은데요?)|는듯해요)?",
            compact,
        )
    )


def is_specific_symptom(value: str) -> bool:
    compact = re.sub(r"\s+", "", value).lower()
    return any(
        not _UNASSERTED_STATE.match(clause[match.end() :])
        for clause in re.split(r"[.!?。！？,，;；\n]+", compact)
        if clause
        for pattern in (_TARGET_STATE, _ROOM_TEMPERATURE, _DISPLAY_STATE, _OBSERVABLE)
        for match in pattern.finditer(clause)
    )


# 12/15: 대화에서 여러 증상을 말하면 하나로 합친다. 예) '난방이 안 돼요' + '온수가 안 나와요'
# → '난방 및 온수 안 됨'. 고장 부위(주제)만 뽑고, 그 밖의 설명은 고객 문장 그대로 남긴다.
_TOPIC_ORDER = ("난방", "온수", "전원")
_DEGREE = r"(?:전혀|계속|자꾸|갑자기|아예|잘|제대로|정상적으로|거의|완전히)*"
_PARTICLE = r"(?:이|가|은|는|도|만|쪽|상태|에서|의)*"
_TOPIC_FAIL = {
    "난방": re.compile(
        r"(?:난방|방바닥|바닥|실내|방)"
        + _PARTICLE
        + _DEGREE
        + r"(?:안(?:돼|되|된|됩|됨|따뜻|들어)|(?:따뜻해지|따뜻하|작동하|들어오)지않|"
        r"차갑|차가워|미지근|불량|불작동|먹통)"
    ),
    "온수": re.compile(
        r"(?:온수|따뜻한물|뜨거운물|더운물)"
        + _PARTICLE
        + _DEGREE
        + r"(?:안(?:나[오와옴옵온]|돼|되|된|됩|됨|뜨거)|(?:나오|작동하)지않|"
        r"차갑|차가워|미지근|불량|불작동|먹통)"
    ),
    "전원": re.compile(
        r"(?:전원|화면|표시창|보일러)" + _PARTICLE + r"(?:전혀|아예|갑자기)*"
        r"(?:안(?:켜|들어)|(?:켜지|들어오)지않)"
    ),
}
# '온수는 나오고 난방이 안 돼요'처럼 앞서 말한 고장이 정상이라고 하면 합치지 않는다.
_WORKS_TAIL = r"(?:은|는|도)(?:잘|제대로|정상적으로)?"
_TOPIC_WORKS = {
    "난방": re.compile(r"(?:난방|방바닥|바닥|방)" + _WORKS_TAIL + r"(?:돼|되|됩|따뜻)"),
    "온수": re.compile(
        r"(?:온수|따뜻한물|뜨거운물|더운물)" + _WORKS_TAIL + r"(?:나[오와옵옴]|돼|되|됩)"
    ),
    "전원": re.compile(r"(?:전원|화면|표시창|보일러)" + _WORKS_TAIL + r"(?:켜[져지]|들어와)"),
}
# 이미 합친 값('난방 및 온수 안 됨', '난방, 온수 및 전원 안 됨')을 다시 읽는다.
_MERGED = re.compile(r"((?:난방|온수|전원)(?:(?:,|및)(?:난방|온수|전원))*)안됨")


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value).rstrip(".!?。！？")


def _topics(value: str) -> tuple[list[str], bool]:
    """(고장 주제 목록, 주제 밖 증상이 남았는지)"""
    compact = _compact(value)
    if merged := _MERGED.fullmatch(compact):
        found = re.findall(r"난방|온수|전원", merged.group(1))
        return list(dict.fromkeys(found)), False
    hits: list[tuple[int, str]] = []
    rest = compact
    for topic, pattern in _TOPIC_FAIL.items():
        for match in pattern.finditer(compact):
            if not _UNASSERTED_STATE.match(compact[match.end() :]):
                hits.append((match.start(), topic))
        rest = pattern.sub(" ", rest)
    ordered = list(dict.fromkeys(topic for _, topic in sorted(hits)))
    return ordered, bool(ordered) and is_specific_symptom(rest)


def symptoms_contradict(values: list[str]) -> bool:
    """뒤에 말한 내용이 앞서 말한 고장을 '된다'고 바로잡으면 True."""
    failing: set[str] = set()
    for value in values:
        compact = _compact(value)
        if any(_TOPIC_WORKS[t].search(compact) for t in failing):
            return True
        failing.update(_topics(value)[0])
    return False


def merge_symptoms(values: list[str]) -> str:
    """여러 증상 값을 하나로. 주제가 둘 이상이면 'A 및 B 안 됨', 아니면 고객 문장을 이어 붙인다."""
    topics: list[str] = []
    others: list[str] = []
    expanded: list[str] = []
    for value in values:
        head, comma, tail = (value or "").partition(",")
        if comma and _MERGED.fullmatch(_compact(head)):
            expanded += [head, *[t for t in tail.split(",") if t.strip()]]
        else:
            expanded.append(value)
    values = expanded
    for value in values:
        if not value or not value.strip():
            continue
        found, has_rest = _topics(value)
        if found and not has_rest:
            topics.extend(t for t in found if t not in topics)
        else:
            others.append(value.strip())
    kept: list[str] = []
    for value in others:
        key = _compact(value)
        if not any(key == _compact(k) for k in kept):
            kept.append(value)
    if len(topics) >= 2:
        names = [t for t in _TOPIC_ORDER if t in topics]
        head = (
            " 및 ".join(names) if len(names) == 2 else ", ".join(names[:-1]) + " 및 " + names[-1]
        ) + " 안 됨"
        return ", ".join([head, *kept])
    plain = [v.strip() for v in values if v and v.strip()]
    if not kept:
        # 주제 하나뿐이면 가장 최근 고객 표현을 그대로 둔다.
        return plain[-1] if plain else ""
    if topics:
        topic_values = [v for v in plain if v not in others]
        kept = [topic_values[-1], *kept] if topic_values else kept
    return ", ".join(kept)
