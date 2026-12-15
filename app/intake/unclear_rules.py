"""알아듣지 못한 고객 답('엥', '뭐요', 'ㅋㅋ', '?')을 다시 묻는 규칙.

알아듣지 못한 답을 '미확인'으로 보고 같은 질문을 반복하면 고객은 영문을 모른 채
보완 횟수만 줄어든다. 이해하지 못했다고 말하고 앞 질문에 맞춰 쉽게 다시 묻는다.
두 번 연속 알아듣지 못하면 사장님 확인으로 넘긴다.

다시 묻기는 항목 보완 횟수(askCounts)에 넣지 않으려고 targetFieldKeys를 비운다.
연속 횟수는 바로 앞 AI 말이 다시 묻기 문구인지로 센다.
"""

import re

from app.intake.contracts import Message
from app.intake.cost_rules import strip_cost_reply
from app.intake.work_category_rules import (
    INSPECTION_SUGGESTION_REASK,
    WORK_CATEGORY_REASK,
    is_inspection_suggestion,
    is_short_yes_or_no,
    is_work_category_question,
)

UNCLEAR_REPLY_PREFIX = "말씀하신 내용을 제가 잘 이해하지 못했어요."
GENERAL_REASK = (
    "지금 보일러에 어떤 문제가 있는지, 또는 어떤 도움을 받고 싶으신지 한 번만 더 알려 주시겠어요?"
)
UNCLEAR_ESCALATION_REPLY = (
    "글로 설명하기 어려우시면 사장님이 직접 확인해 드릴게요. "
    "지금까지 남겨 주신 내용은 사장님께 전달했어요."
)

# 뜻 없이 되묻거나 감탄만 한 짧은 말. 띄어쓰기를 지운 전체 문장과 맞춘다.
_UNCLEAR = re.compile(
    r"(?:엥|에\?|잉|읭|헐|음+|어+\?|"
    r"뭐|뭐요|뭐라고요?|뭐라구요?|뭔데요?|뭔소리|뭔소리예요|뭔말이에요|무슨말이에요|무슨말|무슨소리|"
    r"네\?|예\?|응\?|"
    r"[ㄱ-ㅎㅏ-ㅣ]+|[?？!.~…]+)"
    r"[?？!.~…]*"
)
# 이 단어가 있으면 짧아도 뜻이 있는 답으로 본다.
_MEANINGFUL = re.compile(r"모르|몰라|모름|네$|예$|응$|아니|아뇨")


def is_unclear_reply(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    if not compact or _MEANINGFUL.search(compact) or is_short_yes_or_no(compact):
        return False
    return bool(_UNCLEAR.fullmatch(compact))


def latest_customer_and_previous_reply(
    messages: list[Message],
) -> tuple[Message | None, Message | None]:
    latest_index = next(
        (i for i in range(len(messages) - 1, -1, -1) if messages[i].sender == "CUSTOMER"),
        None,
    )
    if latest_index is None:
        return None, None
    previous = next((m for m in reversed(messages[:latest_index]) if m.sender != "CUSTOMER"), None)
    return messages[latest_index], previous


def follows_unclear_reask(previous: Message | None) -> bool:
    return (
        previous is not None
        and previous.sender == "AI"
        and strip_cost_reply(previous.content).startswith(UNCLEAR_REPLY_PREFIX)
    )


def reask_question(previous: Message | None) -> str:
    """앞 질문에 맞춰 다시 물을 문장을 고른다."""
    content = previous.content if previous is not None and previous.sender == "AI" else ""
    if is_inspection_suggestion(content):
        return INSPECTION_SUGGESTION_REASK
    if is_work_category_question(content):
        return WORK_CATEGORY_REASK
    return GENERAL_REASK
