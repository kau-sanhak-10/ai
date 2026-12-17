"""교체 대상의 보수적 검증과 점검·수리 복수 요청의 확인 흐름."""

import re
from typing import Literal

from app.intake.contracts import CategoryDecision, Message
from app.intake.cost_rules import is_cost_question
from app.intake.intent_rules import has_work_uncertainty, requests_visit
from app.intake.symptom_rules import is_current_symptom_report

INSPECTION_REPAIR_QUESTION = (
    "먼저 상태를 점검받고 필요하면 수리하는 방향을 원하시나요? "
    "판단하기 어려우시면 사장님 확인으로 연결할 수 있어요."
)
VISIT_PURPOSE_QUESTION = (
    "방문을 원하시는군요. 상태 점검을 원하시나요, 수리를 원하시나요? "
    "잘 모르시겠으면 모르겠다고 말씀해 주셔도 괜찮아요."
)
# 이전 문구로 이미 보낸 질문에 대한 답도 같은 방문 목적 답변으로 읽는다.
_LEGACY_VISIT_PURPOSE_QUESTIONS = (
    "방문을 원하시는군요. 상태 점검을 원하시나요, 수리를 원하시나요? "
    "어떤 작업이 필요한지 모르시면 사장님 확인으로 연결할 수 있어요.",
)
REPAIR_QUESTION = (
    "어떤 작업을 원하시나요? 수리가 필요하면 ‘수리’, "
    "판단하기 어려우면 ‘잘 모르겠어요’라고 답해 주세요."
)
REPAIR_SUGGESTION = (
    "수리 방문이 가능한 시간을 찾아볼까요? "
    "‘네’라고 하시면 일정을 알아보고, ‘아니요’라고 하시면 사장님께 확인을 부탁드릴게요."
)
REPAIR_SUGGESTION_REASK = "수리 방문 시간을 먼저 알아볼까요? 지금 바로 예약되지는 않아요."
WORK_CATEGORY_QUESTION = (
    "어떤 작업을 원하시는지 알려주실 수 있을까요? (점검, 수리, 교체 등) "
    "교체라면 부품 교체인지 보일러 본체 전체 교체인지도 알려주세요."
)
PIPE_NOISE_WORK_QUESTION = "어떤 작업을 원하시나요? (점검, 수리 등)"
PIPE_NOISE_PHOTO_REQUEST = (
    "가능하시다면 보일러 본체(모델명 스티커)와 소리가 나는 {target} 부분 사진도 함께 보내주세요."
)
# 같은 문장을 반복하지 않도록 보완 횟수마다 다르게 묻는다. (보완 1번째, 2번째)
WORK_CATEGORY_RETRY_QUESTIONS = (
    "어렵게 생각 안 하셔도 돼요. 고장 난 걸 고치고 싶으신지, "
    "이상이 없는지 봐 주길 원하시는지만 알려 주세요.",
    "가까운 걸 골라 주세요: 고장 수리 / 상태 점검 / 보일러 교체",
)
# 작업 유형을 모르는 고객에게는 점검 한 가지만 제안한다.
# '필요하면 수리'를 붙이면 점검·수리 복수 요청 규칙에 걸려 점검으로 확정되지 않는다.
INSPECTION_SUGGESTION = (
    "정확히 몰라도 괜찮아요. 먼저 방문해서 상태를 점검하는 걸로 접수할까요? "
    "수리가 필요하면 점검할 때 사장님이 안내해 드려요."
)
# 이해하지 못한 답에 다시 물을 때 쓰는 문장. 앞 질문과 같은 질문으로 읽는다.
WORK_CATEGORY_REASK = (
    "보일러가 고장 나서 고치고 싶으신 건지, 상태 점검을 원하시는 건지 알려 주시겠어요?"
)
INSPECTION_SUGGESTION_REASK = (
    "먼저 방문해서 상태를 점검하는 걸로 접수해도 될까요? '네' 또는 '아니요'로 알려 주세요."
)
_WORK_QUESTIONS = (
    WORK_CATEGORY_QUESTION,
    PIPE_NOISE_WORK_QUESTION,
    *(
        f"{PIPE_NOISE_WORK_QUESTION}\n{PIPE_NOISE_PHOTO_REQUEST.format(target=target)}"
        for target in ("배관", "파이프")
    ),
    REPAIR_QUESTION,
    *WORK_CATEGORY_RETRY_QUESTIONS,
    WORK_CATEGORY_REASK,
)
_SUGGESTIONS = (INSPECTION_SUGGESTION, INSPECTION_SUGGESTION_REASK)
WorkCategoryFollowup = Literal[
    "ASK_INSPECTION_REPAIR",
    "ASK_VISIT_PURPOSE",
    "SUGGEST_INSPECTION",
    "INSPECTION_ACCEPTED",
    "REPAIR_ACCEPTED",
    "OWNER_CHECK",
    "UNRESOLVED",
]

_INSPECTION_REPAIR = re.compile(
    r"점검(?:이나|또는|혹은|과|및|하고|/|·)수리|"
    r"수리(?:나|또는|혹은|와|및|하고|/|·)점검|"
    r"점검(?:받고|후|하고)(?:필요하면|필요시)수리"
)
_WORK_WORD = re.compile(r"점검|수리|누수|교체")
_REJECTED_WORK = re.compile(
    r"원하지않|원치않|하지마|하지말|주지마|주지말|말고|아니라|필요없|"
    r"싶(?:지|진)않|싶(?:다는|은)(?:건|것|게|뜻|말|의미)(?:이|가|은|는|도)?아[니닌님닙]"
)
_AGREEMENT = re.compile(
    r"^(?:(?:네|예|응|넵)[,，]?)?"
    r"(?:그렇다|그렇습니다|그래요|그렇게해주세요|그렇게할게요|맞아요|맞습니다|좋아요)"
    r"[.!?~。！？]*$|^(?:네|예|응|넵)[.!?~。！？]*$"
    # 채팅 줄임말 동의: 'ㅇㅇ', 'ㅇㅋ'
    r"|^(?:ㅇㅇ+|ㅇㅋ+|오키|오케이)[.!~]*$"
)
# 채팅 줄임말 거절: 'ㄴㄴ'
_SHORT_REFUSAL = re.compile(r"(?:ㄴㄴ+|노노)[.!~]*")
_AFFIRMATIVE_WISH = r"(?:하고|받고)\s*싶(?:어요|습니다|네요|다|은데요)"
_WORK_REQUEST = re.compile(
    rf"원해|원합|원하|{_AFFIRMATIVE_WISH}(?=$|[\s.!?~。！？,，;；])|"
    r"해주세요|해줘|부탁|요청|진행|와주(?:세요|실)|와줘"
)
_CONDITIONAL_REPAIR = re.compile(r"필요(?:하면|시)(?:에는)?수리")
_WORK_QUOTES = re.compile(
    r""" "[^"\n]*" | '[^'\n]*' | “[^”\n]*” | ‘[^’\n]*’ | 「[^」\n]*」 | 『[^』\n]*』 """, re.X
)
_REPORTED_WORK = re.compile(
    r"(?:점검|수리|누수|교체).*?"
    r"(?:예문|인용|문구|(?:라고|라는|다고|다는)(?:하|했|말|적|써|쓴|들|전))"
)


def _asserted_work_content(content: str) -> str:
    """인용된 요청과 전달·예시 절은 작업 선택의 근거로 사용하지 않는다."""

    def unquote_selection(match: re.Match[str]) -> str:
        word = match.group()[1:-1].strip()
        following = re.sub(r"\s+", "", content[match.end() :])
        # '수리'로 해달라는 실제 선택은 따옴표 안의 예문과 구분한다.
        if _WORK_WORD.fullmatch(word) and re.match(
            r"(?:으로|로|을|를)?(?:원해|원합|해주세요|해줘|받고싶|하고싶|부탁|요청)", following
        ):
            return word
        return " "

    unquoted = _WORK_QUOTES.sub(unquote_selection, content)
    return "\n".join(
        clause
        for clause in re.split(r"[.!?。！？,，;；\n]+", unquoted)
        if not _REPORTED_WORK.search(re.sub(r"\s+", "", clause))
    )


def _work_selection(text: str) -> str:
    selection = re.sub(r"(?:점검|수리|누수|교체)(?:은|는|이|가)?(?:아니고|말고|아니라)", "", text)
    # '누수 수리'는 LEAK 한 작업이며, '누수 수리나 점검'은 여전히 복수 선택이다.
    return selection.replace("누수수리", "누수")


def _is_single_work_request(content: str) -> bool:
    asserted = _asserted_work_content(content)
    text = re.sub(r"\s+", "", asserted)
    selection = _work_selection(text)
    return bool(
        len(set(_WORK_WORD.findall(selection))) == 1
        and not _REJECTED_WORK.search(selection)
        and not re.search(r"취소|싫|싶지않|싶진않", text)
        and not has_work_uncertainty(text)
        and not _CONDITIONAL_REPAIR.search(text)
        and (
            _WORK_REQUEST.search(text)
            or _WORK_REQUEST.search(asserted)
            or re.fullmatch(r"(?:점검|수리|누수|교체)(?:요)?[.!?]*", text)
        )
    )


_UNKNOWN = re.compile(r"몰라|모름|모르")
_REFERENCE_TOPIC = re.compile(r"모델|제조사|브랜드|제품명|오류|에러|코드|연식|종류|이름")


def doesnt_know_work(text: str) -> bool:
    """작업 유형 질문에 '몰라요'로 답했는지 본다. 모델명·제조사를 모른다는 말은 제외한다."""
    text = re.sub(r"\s+", "", text)
    return has_work_uncertainty(text) or bool(
        _UNKNOWN.search(text) and not _REFERENCE_TOPIC.search(text)
    )


def is_visit_purpose_question(content: str) -> bool:
    return content.endswith((VISIT_PURPOSE_QUESTION, *_LEGACY_VISIT_PURPOSE_QUESTIONS))


def is_work_category_question(content: str) -> bool:
    """'몰라요'라는 답에 점검을 제안할 작업 유형 질문인지 본다."""
    return content.endswith(_WORK_QUESTIONS) or is_visit_purpose_question(content)


def is_inspection_suggestion(content: str) -> bool:
    return content.endswith(_SUGGESTIONS)


def is_repair_suggestion(content: str) -> bool:
    return content.endswith((REPAIR_SUGGESTION, REPAIR_SUGGESTION_REASK))


def is_short_yes_or_no(text: str) -> bool:
    """'ㅇㅇ·ㅇㅋ·ㄴㄴ'처럼 자음만 써도 뜻이 있는 동의·거절인지 본다."""
    text = re.sub(r"\s+", "", text)
    return bool(re.fullmatch(r"(?:ㅇㅇ+|ㅇㅋ+)[.!~]*", text) or _SHORT_REFUSAL.fullmatch(text))


def is_agreement(text: str) -> bool:
    """'네·맞아요·ㅇㅇ'처럼 짧게 동의했는지 본다('네?'는 되묻는 말)."""
    compact = re.sub(r"\s+", "", text)
    return _accepts(compact) or bool(re.fullmatch(r"(?:ㅇㅇ+|ㅇㅋ+)[.!~]*", compact))


def _accepts(text: str) -> bool:
    # '네?'는 되묻는 말이므로 동의로 보지 않는다.
    return bool(_AGREEMENT.fullmatch(text)) and not re.search(r"[?？]$", text)


def _accepts_visit(text: str) -> bool:
    # 방문 제안에 대한 답으로만 인정한다. 증상 정정에 대한 동의와 구분한다.
    return _accepts(text) or bool(
        re.fullmatch(
            r"(?:(?:네|예|넵)[,，.!]?)?(?:그렇게|방문)?(?:부탁드려요|부탁드립니다|해주세요)[.!~]*",
            text,
        )
    )


def inspection_suggestion_followup(messages: list[Message]) -> WorkCategoryFollowup | None:
    """작업 유형을 모르는 고객에게 점검을 제안하고, 동의하면 점검으로 확정한다.

    작업 유형은 매 턴 전체 대화로 다시 판단하므로, 앞선 동의도 그 뒤에 고객이
    다른 작업이나 모름을 말하지 않았으면 계속 점검으로 본다.
    방문 목적 질문 뒤의 '몰라요'는 visit_purpose_followup이 같은 제안으로 연결한다.
    """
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
    if previous_reply is None or previous_reply.sender == "OWNER":
        return None
    if is_repair_suggestion(previous_reply.content):
        if _accepts_visit(latest) or re.fullmatch(r"수리(?:요|해주세요)?[.!]*", latest):
            return "REPAIR_ACCEPTED"
        if (
            doesnt_know_work(latest)
            or _SHORT_REFUSAL.fullmatch(latest)
            or re.search(r"^(?:아니|아뇨|싫)|취소|사장님", latest)
        ):
            return "OWNER_CHECK"
        return None
    if is_inspection_suggestion(previous_reply.content):
        if _is_single_work_request(messages[latest_index].content):
            return None
        if _accepts_visit(latest):
            return "INSPECTION_ACCEPTED"
        if (
            doesnt_know_work(latest)
            or _REJECTED_WORK.search(latest)
            or _SHORT_REFUSAL.fullmatch(latest)
            or re.search(r"^(?:아니|아뇨|싫)|취소", latest)
        ):
            return "OWNER_CHECK"
        return None
    if previous_reply.content.endswith(_WORK_QUESTIONS):
        if _is_single_work_request(messages[latest_index].content) or _WORK_WORD.search(latest):
            return None
        return "SUGGEST_INSPECTION" if doesnt_know_work(latest) else None
    # 앞선 점검 제안에 동의한 뒤 다른 작업이나 모름을 말하지 않았으면 점검을 유지한다.
    for i in range(latest_index, -1, -1):
        message = messages[i]
        if message.sender == "OWNER":
            return None
        if message.sender == "CUSTOMER":
            text = re.sub(r"\s+", "", message.content)
            if _WORK_WORD.search(text) or doesnt_know_work(text):
                return None
            continue
        if is_repair_suggestion(message.content):
            answer = messages[i + 1]
            if answer.sender == "CUSTOMER" and _accepts_visit(re.sub(r"\s+", "", answer.content)):
                return "REPAIR_ACCEPTED"
            return None
        if is_inspection_suggestion(message.content):
            answer = next((m for m in messages[i + 1 :] if m.sender == "CUSTOMER"), None)
            accepted = answer is not None and _accepts_visit(re.sub(r"\s+", "", answer.content))
            return "INSPECTION_ACCEPTED" if accepted else None
    return None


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
        and is_visit_purpose_question(previous_reply.content)
    ):
        if _is_single_work_request(messages[latest_index].content):
            return None
        if _REJECTED_WORK.search(latest) or re.search(r"취소|싫", latest):
            return "UNRESOLVED"
        if doesnt_know_work(latest):
            return "SUGGEST_INSPECTION"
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
            if _is_single_work_request(message.content):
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
    if _is_single_work_request(messages[latest_index].content):
        return None

    if (
        previous_reply is not None
        and previous_reply.sender == "AI"
        and previous_reply.content.strip().endswith(INSPECTION_REPAIR_QUESTION)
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
                m.sender == "AI" and m.content.strip().endswith(INSPECTION_REPAIR_QUESTION)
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


_CURRENT_WORK_WISH = re.compile(
    rf"(?P<work>수리|점검)(?:를|을|만)?{_AFFIRMATIVE_WISH}[.!~,，;；。！]*$"
)
_NON_CURRENT_WISH = re.compile(
    r"(?:으|다|라|하|되|돼|오|와|지|이|기|나|가|추|우)면|"
    r"(?:을|올|갈|할|될|날|일|길|울|출)때|경우|가정|예문|라고|라는|했|하셨"
)


def _current_work_wish(content: str) -> CategoryDecision | None:
    text = re.sub(r"\s+", "", content)
    match = _CURRENT_WORK_WISH.search(text)
    if match is None or not _is_single_work_request(content):
        return None
    if set(_WORK_WORD.findall(_work_selection(text))) != {match["work"]}:
        return None
    prefix = text[: match.start()].rstrip(".!~,，;；。！")
    if _NON_CURRENT_WISH.search(prefix):
        return None
    # 가장 가까운 절의 대상만 사용한다. 앞 절의 보일러 증상으로 다른 설비의 희망을 확정하지 않는다.
    prefix = re.split(r"[.!~。！,，;；]+", prefix)[-1]
    # 단독 작업 희망 또는 현재 증상에 이어진 희망만 보완한다. 조건·과거·인용은 제외한다.
    if (
        prefix
        and not is_current_symptom_report(prefix)
        and not re.fullmatch(r"보일러(?:를|는|만|도)?", prefix)
    ):
        return None
    return CategoryDecision(
        value="REPAIR" if match["work"] == "수리" else "INSPECTION", status="CONFIRMED"
    )


def normalize_work_category(
    category: CategoryDecision, messages: list[Message]
) -> CategoryDecision:
    """점검·수리 선택과 교체 대상을 고객 발화로 검증한다. 미확인 후보를 임의로 확정하지 않는다.

    최신 고객의 명시적 교체 대상부터 본다. 단순 후속 답변이면 앞선 고객의 대상 근거를
    재사용하며 AI/OWNER 문구는 근거로 쓰지 않는다. 유한한 규칙 밖의 대상은 다시 확인한다.
    모델이 놓친 명확한 현재의 점검·수리 희망은 고객 원문으로 보완한다.
    """
    latest = next((message for message in reversed(messages) if message.sender == "CUSTOMER"), None)
    if latest is not None and (wish := _current_work_wish(latest.content)):
        category = wish
    if category.value in {"INSPECTION", "REPAIR", "LEAK"} and category.status == "CONFIRMED":
        # 증상을 설명한 것만으로 점검·수리를 선택한 것은 아니다. AI가 나열한 선택지도 제외.
        evidence = {
            "REPAIR": r"수리|고쳐|고치|보수",
            "INSPECTION": r"점검|살펴|봐주|봐줘|확인해|진단",
            "LEAK": r"누수",
        }[category.value]
        for message in reversed(messages):
            if message.sender != "CUSTOMER" or is_cost_question(message.content):
                continue
            text = _work_selection(re.sub(r"[^\S\n]+", "", _asserted_work_content(message.content)))
            for clause in reversed(re.split(r"[.!?。！？,，;；\n]+|지만|(?<=없고)", text)):
                if re.search(evidence, clause) or (
                    category.value == "REPAIR" and _has_target(_PART_REPLACEMENT, clause)
                ):
                    if _REJECTED_WORK.search(clause) or has_work_uncertainty(clause):
                        return CategoryDecision(value=None, status="UNCONFIRMED")
                    if category.value == "LEAK" and not _is_single_work_request(clause):
                        continue
                    return category
        return CategoryDecision(value=None, status="UNCONFIRMED")
    if category.value != "REPLACEMENT" or category.status != "CONFIRMED":
        return category
    for message in reversed(messages):
        if message.sender != "CUSTOMER":
            continue
        text = re.sub(r"\s+", "", _asserted_work_content(message.content))
        part = _has_target(_PART_REPLACEMENT, text)
        unit = _has_target(_UNIT_REPLACEMENT, text)
        if part and unit:
            return CategoryDecision(value=None, status="UNCONFIRMED")
        if part:
            return CategoryDecision(value="REPAIR", status="CONFIRMED")
        if unit:
            return category
    return CategoryDecision(value=None, status="UNCONFIRMED")


# 12/17 QA: 고장 수리가 아닌 작업 요청. 부품 교체는 수리라서 제외한다.
_NON_REPAIR_WISH = (
    r"(?:하고싶|하고파|하려|할래|할게|해주|해줘|해줄|받고싶|받으려|가능|할수있|되나|될까|"
    r"문의|원해|원합|알아보|부탁|요청)"
)
_NON_REPAIR_WORK = re.compile(
    r"(?:교체|새로바꾸|새걸로바꾸|설치|청소)(?:를|을|도|만)?"
    + _NON_REPAIR_WISH
    + r"|바꾸(?:고싶|고파|려)|바꿔(?:주|줘|줄)"
    + r"|(?:옮겨|이전)(?:서)?(?:달|설치|해)?(?:주|줘|줄|수있|하고싶|하려|할래|가능|되나|될까|문의)"
)
_NOT_WISH = re.compile(r"^(?:진|지는|지)?않|^(?:지|진)?마")
# 요청 말 뒤 같은 절에 붙은 부정: '교체해 주실 필요 없어요', '교체하려는 건 아니에요'
_LATER_DENIAL = re.compile(r"필요없|아니|않|싫|말아|마세|생각없")
_CLAUSE_END = re.compile(r"[.!?。！？,，;；\n]|는데|지만|그리고|그런데")


def requests_non_repair_work(text: str) -> bool:
    """교체·설치·이전 설치·청소를 지금 원하는 말인지. 부정·부품 교체는 제외한다."""
    # 따옴표 속 예문·전달한 말은 고객 자신의 요청이 아니다.
    compact = re.sub(r"[^\S\n]+", "", _asserted_work_content(text))
    if _has_target(_PART_REPLACEMENT, compact):
        return False
    for match in _NON_REPAIR_WORK.finditer(compact):
        rest = _CLAUSE_END.split(compact[match.end() :], maxsplit=1)[0]
        if not _NOT_WISH.match(rest) and not _LATER_DENIAL.search(rest):
            return True
    return False
