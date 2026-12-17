"""진단 없이, 고객이 구체적인 상태를 설명했는지만 판단한다."""

import re

# 대상 이름만 언급한 문의와 관찰한 상태를 구별한다. 임의의 단어 사이를
# 무제한 연결하지 않고 조사·상태 수식어 뒤에 실제 상태가 오는 경우만 인정한다.
_TARGET_STATE = re.compile(
    r"(?:온수|따뜻한물|뜨거운물|더운물|난방|방바닥|바닥|전원|점화|차단기|압력)"
    r"(?:이|가|은|는|도|만|쪽|상태|에서|의)*"
    r"(?:전혀|계속|자꾸|갑자기|아예|잘|가끔|너무|거의|완전히|제대로|정상적으로)*"
    r"(?:안(?:나[오와옴옵온]|돼|되|된|됩|됨|켜|들어|붙|돌|올라|내려|"
    # 12/17 QA: '온수가 안 뜨거워요'. 뒤의 부정을 읽도록 활용 어미까지 포함한다.
    r"뜨거(?:워|운|움|웠)?|뜨겁|따뜻(?:해|한|함|했)?)|"
    r"(?:나오|켜지|들어오|작동하|점화되|올라가|내려가)지않|"
    r"불작동|불량|불규칙|불충분|먹통|끊|차갑|차가[워운움웠]|미지근|뜨겁|약해|약함|낮아|낮음|"
    r"높아|높음|떨어|멈|꺼)"
)
# 방을 언급한 것만으로는 증상을 확정하지 않고, 따뜻해지지 않는 상태까지 요구한다.
_ROOM_TEMPERATURE = re.compile(
    r"(?:방|실내|난방|방바닥|바닥)"
    r"(?:이|가|은|는|도|만|쪽|상태|에서|의)*"
    r"(?:전혀|계속|자꾸|갑자기|아예|잘|가끔|너무|거의|완전히|제대로|정상적으로)*"
    r"(?:안따뜻(?:해|하)|따뜻(?:해지|하)지않)"
)
# 12/16 QA: 너무 더운 것도 고장 증상이다. '방이 너무 더워요'를 증상으로 받지 않아
# 증상만 되묻다가 작업 유형도 묻지 않고 사장님 확인으로 넘어갔다.
_OVERHEAT = re.compile(
    r"(?:방|실내|집안?|거실|방바닥|바닥|난방|온수|물|온도|보일러)"
    r"(?:이|가|은|는|도|만|쪽|상태|에서|의)*"
    r"(?:전혀|계속|자꾸|갑자기|아예|너무|좀|조금|많이|엄청|완전히|제대로)*"
    r"(?:(?:더워|덥|뜨거워|뜨겁|과열)(?!하?지(?:않|도않)|진않)|"
    r"안(?:내려|꺼)|(?:내려가|꺼지)지않|조절(?:이|가)?(?:잘)?안)"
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
    r"(?:차가운|미지근한|찬)물(?:이|만|도|가)?나|"
    r"(?:에러|오류)(?:코드)?(?:가|이|는)?(?:[a-z]?\d+|표시|떠|발생)|"
    # 12/17 QA: 고객 말이나 그 요약에서 놓친 관찰 상태들.
    r"(?:뜨겁|뜨거웠|따뜻하|따뜻했)다가?(?:금방|곧|바로|갑자기|점점|이내|다시)*"
    r"(?:차가워|차갑|식|미지근|찬물)|"
    r"(?:(?:켜졌|켜지)다가?(?:꺼졌|꺼지)|(?:꺼졌|꺼지)다가?(?:켜졌|켜지))"
    r"(?:다(?:를|가)?(?:계속|자꾸)*(?:반복|하))?|"
    r"보일러(?:가|는|도)?(?:계속|자꾸|갑자기|저절로)*(?:꺼져|꺼졌|꺼짐|멈춰|멈췄|멈춤|안돌)|"
    r"(?:배관|수도관?|파이프|보일러|계량기)(?:이|가|은|는|도)?(?:꽁꽁)?얼(?:어|었|음|은)|"
    r"그을(?:려|렸|림|음|었)"
)
# 배관·파이프 소음의 현재 진술만 보완한다. 부정·질문·인용·과거 보고는 포함하지 않는다.
_PIPE_NOISE_REPORT = re.compile(
    r"(?P<target>배관|파이프)(?:에서|에서는|쪽에서)?"
    r"(?:이상한|시끄러운|큰)?(?:소리|소음)(?:가|이|는|도)?"
    r"(?:좀|조금|계속|자꾸|가끔|크게|심하게)*"
    r"(?:나(?:요|네요|는데요|고있어요|는것같아요|는거같아요)?|납니다|들려요|들립니다)"
)
# 12/17 QA: 보일러 소음도 파이프 소음처럼 지금 나는 소리만 받는다. 질문·가정·과거·인용·
# 다른 기기의 소리는 제외한다. 소리를 흉내 낸 요약('우웅하는 소리')도 받는다.
_BOILER_NOISE_REPORT = re.compile(
    r"(?P<boiler>보일러(?:에서|에서는|쪽에서|안에서)?)?"
    r"(?P<mimic>[가-힣]{1,6}(?:하는|거리는|대는))?(?:이상한|시끄러운|큰)?(?:소리|소음)"
    r"(?P<report>(?:가|이|는|도)?(?:좀|조금|계속|자꾸|가끔|크게|심하게)*"
    r"(?:나(?:요|네요|는데요|고있어요)?|납니다|들려요|들립니다))?"
)


def boiler_noise_report(value: str) -> bool:
    compact = re.sub(r"\s+", "", value).rstrip(".!~。！")
    match = _BOILER_NOISE_REPORT.fullmatch(compact)
    # 소리를 흉내 냈거나, 보일러에서 지금 난다고 말한 경우만 받는다.
    return bool(match and (match["mimic"] or (match["boiler"] and match["report"])))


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


GREETING = re.compile(r"^(?:안녕(?:하세요|하십니까|하세용)?|여보세요)[\s,.!~?，。！？]*")


def heating_answer(value: str) -> str | None:
    """'난방만 안 되나요, 아니면 온수도 안 나오나요?'에 대한 명시적인 답만 보완한다."""
    compact = re.sub(r"\s+", "", value).rstrip(".!~")
    if re.fullmatch(r"난방만(?:요|이요|입니다)?", compact):
        return "난방만 안 돼요"
    if re.fullmatch(r"(?:둘|두개)다(?:요|예요|안돼요|안됩니다)?", compact):
        return "난방이 안 되고 온수도 안 나와요"
    if re.fullmatch(
        r"온수(?:는|가)?(?:잘)?(?:나와요|나오는데|나오고|나옵니다)[.,!]?"
        r"난방(?:만|이|은)(?:잘)?안(?:돼요|됩니다|되네요)",
        compact,
    ):
        return value
    return None


def heating_complaint(value: str) -> bool:
    """난방 불편만 말한 경우. 온수 등 다른 증상이나 부정·정정이 붙으면 합치지 않는다."""
    compact = re.sub(r"\s+", "", GREETING.sub("", value.strip())).rstrip(".!?。！？")
    return bool(
        re.fullmatch(
            r"(?:좀|조금|너무|계속|많이)?"
            r"(?:집안?|방안?|거실|실내)(?:이|가|은|는)?(?:좀|조금|너무|계속|많이)?"
            r"(?:추워요?|춥네요|추운데요?|추워졌어요|춥습니다|춥다)|"
            r"(?:(?:방|실내|방바닥|바닥|난방)(?:이|가|은|는)?(?:잘|전혀|제대로)?"
            r"(?:안따뜻해|따뜻해지지않아|안따뜻해져|안따뜻해지|따뜻하지않아)|"
            r"난방(?:이|은|만)?(?:잘|전혀|제대로)?(?:안돼|안되|안됩|안됨|불량|불작동))"
            r"(?:요|네요|니다|는(?:거|것)같(?:아요|은데요?)|는듯해요)?",
            compact,
        )
    )


def pipe_noise_target(value: str) -> str | None:
    """명시적으로 소음을 보고한 경우 고객이 쓴 대상 이름을 반환한다."""
    compact = re.sub(r"\s+", "", value).rstrip(".!~。！")
    match = _PIPE_NOISE_REPORT.fullmatch(compact)
    return match["target"] if match else None


def is_specific_symptom(value: str) -> bool:
    compact = re.sub(r"\s+", "", value).lower()
    return (
        pipe_noise_target(value) is not None
        or boiler_noise_report(value)
        or any(
            not _UNASSERTED_STATE.match(clause[match.end() :])
            for clause in re.split(r"[.!?。！？,，;；\n]+", compact)
            if clause
            for pattern in (
                _TARGET_STATE,
                _ROOM_TEMPERATURE,
                _OVERHEAT,
                _DISPLAY_STATE,
                _OBSERVABLE,
            )
            for match in pattern.finditer(clause)
        )
    )


def is_current_symptom_report(value: str) -> bool:
    """작업 희망 바로 앞의 절 전체가 현재의 증상 진술인지 보수적으로 확인한다."""
    compact = re.sub(r"\s+", "", value).lower()
    if pipe_noise_target(compact) is not None:
        return True
    # 일반 증상 검색과 달리 문장 전체를 검사해, 뒤에 붙은 다른 설비·조건·인용을 허용하지 않는다.
    subject = r"(?:(?:보일러|조절기)(?:의|가|는|에서|쪽|이|은)?)?"
    ending = (
        r"(?:요|네요|어요|아요|습니다|니다|다|서|서요|고|고요|와요|와서|져요|져서|"
        r"겨요|겨서|해요|해서|하네요|했어요|졌어요|겼어요|는데|는데요|은데요|아|어)?"
    )
    return is_specific_symptom(compact) and any(
        re.fullmatch(subject + "(?:" + pattern.pattern + ")" + ending, compact)
        for pattern in (_TARGET_STATE, _ROOM_TEMPERATURE, _DISPLAY_STATE, _OBSERVABLE)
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
# '난방이 잘 돼요'처럼 이/가도 정정으로 본다. '온수가 나오지 않아요'는 정상이 아니다.
_WORKS_TAIL = r"(?:은|는|도|이|가)(?:잘|제대로|정상적으로)?"
_NOT_NEGATED = r"(?!하?지(?:않|못|도않))"
_TOPIC_WORKS = {
    "난방": re.compile(
        r"(?:난방|방바닥|바닥|방)" + _WORKS_TAIL + r"(?:돼|되|됩|따뜻)" + _NOT_NEGATED
    ),
    "온수": re.compile(
        r"(?:온수|따뜻한물|뜨거운물|더운물)"
        + _WORKS_TAIL
        + r"(?:나[오와옵옴]|돼|되|됩)"
        + _NOT_NEGATED
    ),
    "전원": re.compile(
        r"(?:전원|화면|표시창|보일러)" + _WORKS_TAIL + r"(?:켜[져지]|들어와)" + _NOT_NEGATED
    ),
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


def _topic_head(topics: list[str]) -> str:
    names = [t for t in _TOPIC_ORDER if t in topics]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " 및 " + names[-1]
    return joined + " 안 됨"


def symptom_summary(value: str) -> str:
    """확인 질문에 보일 짧은 증상. 난방·온수·전원 고장은 'A 안 됨', 그 밖은 고객 표현 그대로."""
    topics, _ = _topics(value)
    if topics:
        return _topic_head(topics)
    return value.strip().rstrip(".!?。！？")


# 12/15: 고객이 증상을 바꿔 말하면 덕구가 'oo → oo'로 보여 주고 확인받는다.
SYMPTOM_CHANGE_INTRO = "말씀하신 증상이 처음과 달라서 확인할게요."
SYMPTOM_CHANGE_ASK = "맞으면 '네', 아니면 맞는 증상을 알려 주세요."
_CHANGE_LINE = re.compile(r"^증상: (.+) → (.+)$", re.M)


def symptom_change_question(before: str, after: str) -> str:
    return f"{SYMPTOM_CHANGE_INTRO}\n증상: {before} → {after}\n{SYMPTOM_CHANGE_ASK}"


def asked_symptom_change(content: str) -> str | None:
    """덕구의 확인 질문이면 바뀐 뒤 증상을 돌려준다."""
    if SYMPTOM_CHANGE_INTRO not in content or SYMPTOM_CHANGE_ASK not in content:
        return None
    match = _CHANGE_LINE.search(content)
    return match.group(2).strip() if match else None


def symptoms_contradict(values: list[str]) -> bool:
    """뒤에 말한 내용이 앞서 말한 고장을 '된다'고 바로잡으면 True."""
    failing: set[str] = set()
    for value in values:
        compact = _compact(value)
        if any(_TOPIC_WORKS[t].search(compact) for t in failing):
            return True
        failing.update(_topics(value)[0])
    return False


# 이미 합친 값의 앞부분('난방, 온수 및 전원 안 됨')과 뒤에 붙은 다른 증상을 나눈다.
_MERGED_PREFIX = re.compile(
    r"^\s*((?:난방|온수|전원)(?:\s*(?:,|및)\s*(?:난방|온수|전원))*\s*안\s*됨)\s*(?:,(.*))?$",
    re.S,
)
_CLAUSE_END = re.compile(r"(?<=[.!?。！？])\s+|\s*[,，]\s*|\n+")
# 고장 문장을 지운 뒤 남아도 뜻이 없는 이음말·어미
_FILLER = re.compile(
    r"(?:그리고|그런데|근데|또|및|고|요|어요|아요|는데|은데|인데|서|며|구요|네요|[.!?~。！？])"
)


def _clean(text: str) -> str:
    text = re.sub(r"^\s*(?:그리고|그런데|근데|또)\s+", "", text)
    return text.strip().rstrip(".!?~。！？").strip()


def _split(value: str) -> tuple[list[str], list[str]]:
    """(고장 주제, 그 밖의 설명). 설명은 고객 표현 그대로 남긴다.

    한 문장 안에서 고장과 다른 설명을 안전하게 나눌 수 없으면 그 문장을 통째로 남긴다.
    """
    if _MERGED.fullmatch(_compact(value)):
        return _topics(value)[0], []
    topics: list[str] = []
    extras: list[str] = []
    for clause in _CLAUSE_END.split(value):
        clause = _clean(clause)
        if not clause:
            continue
        found = _topics(clause)[0]
        if not found:
            extras.append(clause)
            continue
        topics.extend(t for t in found if t not in topics)
        leftover = _compact(clause)
        for pattern in (*_TOPIC_FAIL.values(), *_TOPIC_WORKS.values()):
            leftover = pattern.sub("", leftover)
        if re.search(r"[가-힣A-Za-z0-9]{2,}", _FILLER.sub("", leftover)):
            extras.append(clause)
    return topics, extras


def merge_symptoms(values: list[str]) -> str:
    """여러 증상 값을 하나로. 주제가 둘 이상이면 'A 및 B 안 됨'에 다른 설명을 이어 붙인다.

    주제가 하나뿐이면 가장 최근 고객 표현을 그대로 두고, 거기 없는 설명만 덧붙인다.
    """
    expanded: list[str] = []
    for value in values:
        if not value or not value.strip():
            continue
        if merged := _MERGED_PREFIX.match(value):
            expanded.append(merged.group(1))
            expanded += [t for t in (merged.group(2) or "").split(",") if t.strip()]
        else:
            expanded.append(value)
    topics: list[str] = []
    extras: list[str] = []
    topic_values: list[str] = []
    for value in expanded:
        found, more = _split(value)
        topics.extend(t for t in found if t not in topics)
        if found:
            topic_values.append(value.strip())
        for extra in more:
            if not any(_compact(extra) == _compact(e) for e in extras):
                extras.append(extra)
    if len(topics) >= 2:
        return ", ".join([_topic_head(topics), *extras])
    if topic_values:
        latest = topic_values[-1]
        rest = [e for e in extras if _compact(e) not in _compact(latest)]
        return ", ".join([latest, *rest])
    return ", ".join(extras)
