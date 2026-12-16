"""보일러 업무와 다른 설비의 요청을 구분한다. 업체의 작업 종류와 설비 범위는 별개다."""

import re

from app.intake.contracts import AnalyzeRequest, Message, RawObservation, Understanding
from app.intake.cost_rules import is_cost_question
from app.intake.symptom_rules import heating_complaint, is_specific_symptom, symptom_summary

UNSUPPORTED_SERVICE_REASON = "보일러 외 설비 업무는 지원하지 않음"
UNSUPPORTED_SERVICE_REPLY = (
    "이 업체는 보일러 관련 점검·수리·교체만 접수할 수 있어요. "
    "다른 설비의 수리나 설치는 지원하지 않아요."
)
_OTHER_EQUIPMENT = (
    r"에어컨|냉장고|세탁기|건조기|식기세척기|전자레인지|텔레비전|"
    r"(?<![a-z0-9])TV(?![a-z0-9])|컴퓨터|노트북|"
    r"휴대폰|스마트폰|도어락|자동차"
)
_OTHER = re.compile(_OTHER_EQUIPMENT, re.I)
_DENIED_TARGET = re.compile(
    r"(?:보일러|" + _OTHER_EQUIPMENT + r")(?:수리|설치|점검|교체)?"
    r"(?:은|는|이|가|을|를|도|만)?"
    r"(?:말고|아니고|아니라|아닌|빼고|제외하고|안해도|안해|안하|하지않|하지말|필요없|원하지않)",
    re.I,
)
_NORMAL_BOILER = re.compile(r"보일러(?:는|가|도)?(?:정상|괜찮|문제없)")
_BOILER_COMPONENT = re.compile(r"난방|온수|조절기|분배기|배관|연통|방바닥|따뜻한물|뜨거운물")
_BOILER_STATE = re.compile(r"^(?:전원|화면|표시창|누수|물샘|소음|에러|오류)")
_SERVICE_REQUEST = re.compile(
    r"수리|점검|교체|설치|청소|시공|공사|고장|고쳐|고치|가능|해주|해줘|되나|해요|취급|"
    r"원해|원합|원하|비용|출장비|가격|견적"
)
_SHORT_WORK_REPLY = re.compile(
    r"(?:점검|수리|교체|누수)(?:을|를|만)?(?:요|해주세요|해줘|하고싶어요|받고싶어요)?[.!?~]*$"
)
_QUOTES = re.compile(r""""[^"\n]*"|'[^'\n]*'|“[^”\n]*”|‘[^’\n]*’""")
_SEPARATOR = re.compile(r"[.!?。！？,，;；\n]+|그리고|그런데|지만")
_EQUIPMENT = re.compile(r"보일러|" + _OTHER_EQUIPMENT, re.I)
_CANONICAL_FAILURE = re.compile(
    r"(?:난방|온수|전원)(?:\s*(?:,|및)\s*(?:난방|온수|전원))*\s*안\s*됨"
)
_LEAK_REPORT = re.compile(
    r"(?:(?:보일러|배관|파이프)(?:에서|에서는|쪽에서|가|는|이|은)?)?"
    r"(?:물(?:이|가)?(?:샘|새(?:요|네요|고있어요|고있습니다))|"
    r"누수(?:가|이)?(?:나요|있어요|발생해요)?)"
    r"[.!~。！]*"
)


def _active_text(text: str) -> str:
    text = _QUOTES.sub("", text)
    return _NORMAL_BOILER.sub("", _DENIED_TARGET.sub("", re.sub(r"\s+", "", text)))


def has_other_equipment(text: str) -> bool:
    return bool(_OTHER.search(_active_text(text)))


def _supported_clause(text: str) -> bool:
    active = _active_text(text)
    return "보일러" in active or bool(
        (
            _BOILER_COMPONENT.search(active)
            or _BOILER_STATE.search(active)
            or heating_complaint(text)
        )
        and not _OTHER.search(active)
    )


def _service_spans(content: str) -> list[tuple[int, int, bool]]:
    """원문 위치를 보존해 설비별로 나눈다. 타 설비 뒤의 생략된 요청도 그 설비에 묶는다."""
    masked = _QUOTES.sub(lambda match: " " * len(match.group()), content)
    boundaries = {0, len(content)}
    boundaries.update(match.end() for match in _SEPARATOR.finditer(masked))
    boundaries.update(match.start() for match in _EQUIPMENT.finditer(masked))
    positions = sorted(boundaries)
    has_foreign_target = bool(_OTHER.search(masked))
    boiler = not has_foreign_target
    spans = []
    for start, end in zip(positions[:-1], positions[1:], strict=True):
        part = content[start:end]
        active = _active_text(part)
        independent_boiler = (
            "보일러" in active or _BOILER_COMPONENT.search(active) or heating_complaint(part)
        )
        if _supported_clause(part) and (boiler or not has_foreign_target or independent_boiler):
            boiler = True
        elif has_other_equipment(part):
            boiler = False
        spans.append((start, end, boiler))
    return spans


def _supported(text: str) -> bool:
    return any(
        boiler and _supported_clause(text[start:end]) for start, end, boiler in _service_spans(text)
    )


def _known_unsupported(text: str) -> bool:
    return has_other_equipment(text) and not _supported(text)


def is_unsupported_service(request: AnalyzeRequest, raw: Understanding) -> bool:
    latest = next((m for m in reversed(request.messages) if m.sender == "CUSTOMER"), None)
    if latest is None or _supported(latest.content):
        return False
    if _OTHER.search(latest.content) and not has_other_equipment(latest.content):
        return False
    if _known_unsupported(latest.content):
        return True
    evidence = raw.unsupportedServiceEvidence
    if (
        evidence is not None
        and evidence.messageId == latest.messageId
        and evidence.observedText.strip() == latest.content.strip()
        and latest.content.strip()
        and not re.search(r"예문|인용|문구", latest.content)
        and _SERVICE_REQUEST.search(latest.content)
        and not _SHORT_WORK_REPLY.fullmatch(re.sub(r"\s+", "", latest.content))
        and not is_cost_question(latest.content)
    ):
        return True
    # 다른 설비가 불가하다는 안내 직후의 생략된 비용 질문도 그 설비의 문맥을 유지한다.
    previous = next((m for m in reversed(request.messages) if m.sender != "CUSTOMER"), None)
    return bool(
        previous
        and previous.sender == "AI"
        and previous.content == UNSUPPORTED_SERVICE_REPLY
        and is_cost_question(latest.content)
    )


def outside_service_clauses(content: str) -> list[str]:
    return [content[start:end] for start, end, boiler in _service_spans(content) if not boiler]


def boiler_service_messages(messages: list[Message], blocked_id: int | None) -> list[Message]:
    """다른 설비의 수리 단어를 현재·후속 턴의 보일러 작업 선택으로 재사용하지 않는다."""
    result = []
    for index, message in enumerate(messages):
        if message.sender != "CUSTOMER":
            result.append(message)
            continue
        following = messages[index + 1] if index + 1 < len(messages) else None
        if (
            message.messageId == blocked_id
            or _known_unsupported(message.content)
            or (
                following
                and following.sender == "AI"
                and following.content == UNSUPPORTED_SERVICE_REPLY
            )
        ):
            continue
        spans = _service_spans(message.content)
        if all(boiler for _, _, boiler in spans):
            result.append(message)
            continue
        content = "".join(
            message.content[start:end] for start, end, boiler in spans if boiler
        ).strip()
        if content:
            result.append(message.model_copy(update={"content": content}))
    return result


def _supports_value(item: RawObservation, excerpt: str) -> bool:
    if not item.value or has_other_equipment(item.value):
        return False
    compact_value = re.sub(r"\s+", "", item.value).casefold()
    if compact_value in re.sub(r"\s+", "", excerpt).casefold():
        return True
    if item.fieldKey != "symptom" or not is_specific_symptom(excerpt):
        return False
    # 물샘·누수 정규화도 현재 원문이 같은 현상을 직접 설명할 때만 보존한다.
    if compact_value in {"물샘", "누수"} and _LEAK_REPORT.fullmatch(re.sub(r"\s+", "", excerpt)):
        return True
    value_summary, source_summary = symptom_summary(item.value), symptom_summary(excerpt)
    if normalized := re.fullmatch(r"(난방|온수|전원)(?:불작동|안됨)", compact_value):
        value_summary = f"{normalized[1]} 안 됨"
    if not all(
        _CANONICAL_FAILURE.fullmatch(summary) for summary in (value_summary, source_summary)
    ):
        return False
    value_topics = set(re.findall(r"난방|온수|전원", value_summary))
    # 화면 미표시를 전원 고장으로 확대 해석하지 않는다.
    if "전원" in value_topics and "전원" not in excerpt:
        return False
    return value_topics <= set(re.findall(r"난방|온수|전원", source_summary))


def boiler_service_observations(
    observations: list[RawObservation], original: list[Message], filtered: list[Message]
) -> list[RawObservation]:
    """복합 인용은 실제로 겹치는 보일러 원문이 값을 뒷받침할 때만 좁혀서 보존한다."""
    original_texts = {m.messageId: m.content for m in original if m.sender == "CUSTOMER"}
    boiler_texts = {m.messageId: m.content for m in filtered if m.sender == "CUSTOMER"}
    result = []
    for item in observations:
        message_id = item.evidence.messageId
        # 잘못된 근거 ID·다른 출처에 대한 기존 반환 직전 검증은 우회하지 않는다.
        if item.source != "CUSTOMER" or message_id not in original_texts:
            result.append(item)
            continue
        if message_id not in boiler_texts:
            continue
        source = original_texts[message_id]
        if source == boiler_texts[message_id]:
            result.append(item)
            continue
        if not item.observedText or not item.observedText.strip():
            continue
        narrowed = None
        for quote in re.finditer(re.escape(item.observedText), source):
            for start, end, boiler in _service_spans(source):
                left, right = max(start, quote.start()), min(end, quote.end())
                if not boiler or left >= right:
                    continue
                excerpt = source[left:right].strip()
                if _supports_value(item, excerpt):
                    narrowed = item.model_copy(update={"observedText": excerpt})
                    break
            if narrowed is not None:
                break
        if narrowed is not None:
            result.append(narrowed)
    return result
