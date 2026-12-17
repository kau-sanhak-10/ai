"""접수와 무관한 최신 발화의 근거를 검증하고 원래 질문으로 안내한다."""

import re

from app.intake.contracts import AnalyzeRequest, Message, Understanding
from app.intake.symptom_rules import is_specific_symptom
from app.intake.unclear_rules import (
    GENERAL_REASK,
    HEATING_QUESTION,
    is_heating_question,
    is_unclear_reply,
)
from app.intake.work_category_rules import is_short_yes_or_no

OFF_TOPIC_REASON = "보일러 접수와 무관한 답변으로 기존 질문 안내"
OFF_TOPIC_REPLY = "보일러 접수와 관련된 내용으로 답해주세요."

_SHORT_ANSWER = re.compile(
    r"(?:네|예|응|넵|아니요|아뇨|좋아요|감사합니다|고마워요|안녕하세요|"
    r"(?:(?:잘|아직|정확히|전혀|저도|저는))*"
    r"(?:몰라(?:요)?|모름|모르겠(?:어|어요|는데요|습니다|네요)?))[.!~?]*"
)
_WORK_TOPIC = re.compile(r"점검|수리|교체|누수")
_TIME_ANSWER = re.compile(
    r"(?:오늘|내일|모레|어제|그제|그저께|지난주|이번주|다음주|오전|오후|저녁|아침|점심|밤|\d)"
    r"[\d시분월일년주전후부터쯤경째요은는이가오전후아침점심저녁밤.!~:-]*"
)


def is_off_topic(request: AnalyzeRequest, raw: Understanding) -> bool:
    latest = next((m for m in reversed(request.messages) if m.sender == "CUSTOMER"), None)
    evidence = raw.offTopicEvidence
    if latest is None or evidence is None:
        return False
    # 부분 인용으로 혼합 발화를 차단하거나 이전 고객의 발화를 재사용하지 않는다.
    if (
        evidence.messageId != latest.messageId
        or evidence.observedText.strip() != latest.content.strip()
        or not latest.content.strip()
    ):
        return False
    compact = re.sub(r"\s+", "", latest.content)
    if (
        is_specific_symptom(latest.content)
        or is_unclear_reply(latest.content)
        or is_short_yes_or_no(compact)
        or _SHORT_ANSWER.fullmatch(compact)
        or _TIME_ANSWER.fullmatch(compact)
        or (raw.workCategory.status == "CONFIRMED" and _WORK_TOPIC.search(compact))
    ):
        return False
    # 같은 메시지에 새 사진이나 접수정보가 있으면 그 입력을 우선 처리한다.
    if any(p.messageId == latest.messageId for p in request.photos):
        return False
    return not any(
        item.evidence.messageId == latest.messageId and item.value is not None
        for item in raw.observations
    )


def redirect_question(previous: Message | None) -> str:
    if previous is None or previous.sender != "AI":
        return GENERAL_REASK
    if is_heating_question(previous.content):
        return HEATING_QUESTION
    # 직전 사진 판독 안내와 반복된 무관 안내는 다시 붙이지 않는다.
    question = previous.content.rsplit("\n\n", 1)[-1].strip()
    if not question or question.startswith(("안녕하세요", OFF_TOPIC_REPLY)):
        return GENERAL_REASK
    return question
