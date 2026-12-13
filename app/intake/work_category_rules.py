"""교체 대상의 보수적 검증과 점검·수리 복수 요청의 확인 흐름."""

import re
from typing import Literal

from app.intake.contracts import CategoryDecision, Message
from app.intake.intent_rules import has_work_uncertainty, requests_visit

INSPECTION_REPAIR_QUESTION = (
    "먼저 상태를 점검받고 필요하면 수리하는 방향을 원하시나요? "
    "판단하기 어려우시면 사장님 확인으로 연결할 수 있어요."
)
VISIT_PURPOSE_QUESTION = (
    "방문을 원하시는군요. 상태 점검을 원하시나요, 수리를 원하시나요? "
    "어떤 작업이 필요한지 모르시면 사장님 확인으로 연결할 수 있어요."
)
WorkCategoryFollowup = Literal[
    "ASK_INSPECTION_REPAIR", "ASK_VISIT_PURPOSE", "OWNER_CHECK", "UNRESOLVED"
]

_INSPECTION_REPAIR = re.compile(
    r"점검(?:이나|또는|혹은|과|및|하고|/|·)수리|"
    r"수리(?:나|또는|혹은|와|및|하고|/|·)점검|"
    r"점검(?:받고|후|하고)(?:필요하면|필요시)수리"
)
_WORK_WORD = re.compile(r"점검|수리|누수|교체")
_REJECTED_WORK = re.compile(r"원하지않|원치않|하지마|하지말|주지마|주지말|말고|아니라|필요없")
_AGREEMENT = re.compile(
    r"^(?:(?:네|예|응|넵)[,，]?)?"
    r"(?:그렇다|그렇습니다|그래요|그렇게해주세요|그렇게할게요|맞아요|맞습니다|좋아요)"
    r"[.!?~。！？]*$|^(?:네|예|응|넵)[.!?~。！？]*$"
)
_WORK_REQUEST = re.compile(
    r"원해|원합|원하|받고싶|해주세요|해줘|부탁|요청|진행|와주(?:세요|실)|와줘"
)
_CONDITIONAL_REPAIR = re.compile(r"필요(?:하면|시)(?:에는)?수리")


def _work_selection(text: str) -> str:
    selection = re.sub(r"(?:점검|수리|누수|교체)(?:은|는|이|가)?(?:아니고|말고|아니라)", "", text)
    # '누수 수리'는 LEAK 한 작업이며, '누수 수리나 점검'은 여전히 복수 선택이다.
    return selection.replace("누수수리", "누수")


def _is_single_work_request(text: str) -> bool:
    selection = _work_selection(text)
    return bool(
        len(set(_WORK_WORD.findall(selection))) == 1
        and not _REJECTED_WORK.search(selection)
        and not re.search(r"취소|싫|싶지않|싶진않", text)
        and not has_work_uncertainty(text)
        and not _CONDITIONAL_REPAIR.search(text)
        and (
            _WORK_REQUEST.search(text)
            or re.fullmatch(r"(?:점검|수리|누수|교체)(?:요)?[.!?]*", text)
        )
    )


def visit_purpose_followup(
    messages: list[Message], category: CategoryDecision
) -> WorkCategoryFollowup | None:
    latest_index = next(
        (i for i in range(len(messages) - 1, -1, -1) if messages[i].sender == "CUSTOMER"),
        None,
    )
    if latest_index is None:
        return None
    latest = re.sub(r"\s+", "", messages[latest_index].content)
    previous_reply = next(
        (m for m in reversed(messages[:latest_index]) if m.sender != "CUSTOMER"), None
    )
    if previous_reply is not None and previous_reply.sender == "OWNER":
        return None
    if (
        previous_reply is not None
        and previous_reply.sender == "AI"
        and previous_reply.content.endswith(VISIT_PURPOSE_QUESTION)
    ):
        if _is_single_work_request(latest):
            return None
        if _REJECTED_WORK.search(latest) or re.search(r"취소|싫", latest):
            return "UNRESOLVED"
        if has_work_uncertainty(latest):
            return "OWNER_CHECK"
        if _AGREEMENT.fullmatch(latest) or requests_visit(messages[latest_index].content):
            return "ASK_VISIT_PURPOSE"
        return "UNRESOLVED"
    if not requests_visit(messages[latest_index].content):
        return None
    # 방문 의사만으로 모델이 점검·수리를 확정하지 못하게 한다.
    # 최신 고객의 작업 요청을 우선하며 AI의 선택지 문구는 근거로 쓰지 않는다.
    category_word = {
        "INSPECTION": "점검",
        "REPAIR": "수리",
        "LEAK": "누수",
        "REPLACEMENT": "교체",
    }.get(category.value)
    for message in reversed(messages[: latest_index + 1]):
        if message.sender == "OWNER":
            break
        text = re.sub(r"\s+", "", message.content)
        if message.sender == "CUSTOMER" and _WORK_WORD.search(text):
            if category.status != "CONFIRMED" or set(_WORK_WORD.findall(_work_selection(text))) != {
                category_word
            }:
                break
            if _is_single_work_request(text):
                return None
            if (
                _REJECTED_WORK.search(text)
                or re.search(r"취소|싫|싶지않|싶진않", text)
                or has_work_uncertainty(text)
                or _CONDITIONAL_REPAIR.search(text)
            ):
                break
            # 같은 작업을 언급한 일정 문의만으로 기존 요청을 미확인으로 돌리지 않는다.
            # 거절·복수 선택이 없을 때만 더 앞선 고객의 명시적 작업 요청을 확인한다.
    return "ASK_VISIT_PURPOSE"


def inspection_repair_followup(messages: list[Message]) -> WorkCategoryFollowup | None:
    """복수 요청의 확인은 한 번만 한다. 동의는 단일 작업 확정 대신 사람 확인으로 연결한다."""
    latest_index = next(
        (i for i in range(len(messages) - 1, -1, -1) if messages[i].sender == "CUSTOMER"),
        None,
    )
    if latest_index is None:
        return None
    latest = re.sub(r"\s+", "", messages[latest_index].content)
    preceding = messages[:latest_index]
    previous_reply = next((m for m in reversed(preceding) if m.sender != "CUSTOMER"), None)
    if previous_reply is not None and previous_reply.sender == "OWNER":
        return None

    # 최신 고객이 한 작업으로 바꿨으면 이전 복수 요청을 다시 적용하지 않는다.
    if _is_single_work_request(latest):
        return None

    if (
        previous_reply is not None
        and previous_reply.sender == "AI"
        and previous_reply.content.strip() == INSPECTION_REPAIR_QUESTION
    ):
        if (
            _AGREEMENT.fullmatch(latest)
            or has_work_uncertainty(latest)
            or (_CONDITIONAL_REPAIR.search(latest) and not _REJECTED_WORK.search(latest))
        ):
            return "OWNER_CHECK"
        if _INSPECTION_REPAIR.search(latest) and not _REJECTED_WORK.search(latest):
            return "OWNER_CHECK"
        # 거절·다른 답변을 동의나 단일 작업으로 확정하지 않는다.
        return "UNRESOLVED"

    # 증상 보완을 먼저 한 경우에도 앞선 고객의 복수 요청을 이어서 확인한다.
    for i in range(latest_index, -1, -1):
        message = messages[i]
        if message.sender == "OWNER":
            return None
        if message.sender != "CUSTOMER":
            continue
        text = re.sub(r"\s+", "", message.content)
        if _INSPECTION_REPAIR.search(text) and not _REJECTED_WORK.search(text):
            asked = any(
                m.sender == "AI" and m.content.strip() == INSPECTION_REPAIR_QUESTION
                for m in messages[i + 1 : latest_index]
            )
            return "UNRESOLVED" if asked else "ASK_INSPECTION_REPAIR"
        if _WORK_WORD.search(text):
            return None
    return None


_PART = r"(?:부품|밸브|펌프|센서|배관|조절기|리모컨|열교환기|분배기|기판|점화플러그)(?:본체)?"
_UNIT = r"보일러(?:본체(?:전체)?|전체|기기)?"
_REPLACE = r"(?:교체|바꾸|바꿔)"
_BETWEEN = r"(?:를|을|만|도|는|은|부터|먼저|통째로|통째|전부|새것으로|새걸로|새제품으로)*"
_PART_REPLACEMENT = re.compile(_PART + _BETWEEN + _REPLACE)
_UNIT_REPLACEMENT = re.compile(_UNIT + _BETWEEN + _REPLACE)
_DENIED = re.compile(r"^(?:하)?(?:지않|지마|안하|안해|말아|는아니|가아니|는원치않|할생각없)")


def _has_target(pattern: re.Pattern[str], text: str) -> bool:
    return any(not _DENIED.match(text[match.end() :]) for match in pattern.finditer(text))


def normalize_work_category(
    category: CategoryDecision, messages: list[Message]
) -> CategoryDecision:
    """확정된 REPLACEMENT 후보만 검사한다. 미확인 후보를 임의로 확정하지 않는다.

    최신 고객의 명시적 교체 대상부터 본다. 단순 후속 답변이면 앞선 고객의 대상 근거를
    재사용하며 AI/OWNER 문구는 근거로 쓰지 않는다. 유한한 규칙 밖의 대상은 다시 확인한다.
    """
    if category.value != "REPLACEMENT" or category.status != "CONFIRMED":
        return category
    for message in reversed(messages):
        if message.sender != "CUSTOMER":
            continue
        text = re.sub(r"\s+", "", message.content)
        part = _has_target(_PART_REPLACEMENT, text)
        unit = _has_target(_UNIT_REPLACEMENT, text)
        if part and unit:
            return CategoryDecision(value=None, status="UNCONFIRMED")
        if part:
            return CategoryDecision(value="REPAIR", status="CONFIRMED")
        if unit:
            return category
    return CategoryDecision(value=None, status="UNCONFIRMED")
