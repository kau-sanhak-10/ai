"""보일러 업무와 다른 설비의 요청을 구분한다. 업체의 작업 종류와 설비 범위는 별개다."""

import re

from app.intake.contracts import AnalyzeRequest, Message, Understanding
from app.intake.cost_rules import is_cost_question
from app.intake.symptom_rules import heating_complaint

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


def _active_text(text: str) -> str:
    text = _QUOTES.sub("", text)
    return _NORMAL_BOILER.sub("", _DENIED_TARGET.sub("", re.sub(r"\s+", "", text)))


def has_other_equipment(text: str) -> bool:
    return bool(_OTHER.search(_active_text(text)))


def _supported(text: str) -> bool:
    active = _active_text(text)
    return "보일러" in active or bool(
        (
            _BOILER_COMPONENT.search(active)
            or _BOILER_STATE.search(active)
            or heating_complaint(text)
        )
        and not _OTHER.search(active)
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
    return [clause for clause in _SEPARATOR.split(content) if _known_unsupported(clause)]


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
        if not outside_service_clauses(message.content):
            result.append(message)
            continue
        parts = []
        start = 0
        for separator in [*_SEPARATOR.finditer(message.content), None]:
            end = separator.start() if separator else len(message.content)
            next_start = separator.end() if separator else end
            if not _known_unsupported(message.content[start:end]):
                parts.append(message.content[start:next_start])
            start = next_start
        content = "".join(parts).strip()
        if content:
            result.append(message.model_copy(update={"content": content}))
    return result
