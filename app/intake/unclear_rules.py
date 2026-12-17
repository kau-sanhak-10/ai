"""알아듣지 못한 고객 답('엥', '뭐요', 'ㅋㅋ', '?')을 다시 묻는 규칙.

알아듣지 못한 답을 '미확인'으로 보고 같은 질문을 반복하면 고객은 영문을 모른 채
보완 횟수만 줄어든다. 이해하지 못했다고 말하고 앞 질문에 맞춰 쉽게 다시 묻는다.
두 번 연속 알아듣지 못하면 사장님 확인으로 넘긴다.

다시 묻기는 항목 보완 횟수(askCounts)에 넣지 않으려고 targetFieldKeys를 비운다.
연속 횟수는 바로 앞 AI 말이 다시 묻기 문구인지로 센다.
"""

import re

from app.intake.contracts import Message
from app.intake.cost_rules import is_cost_question, strip_cost_reply
from app.intake.work_category_rules import (
    INSPECTION_SUGGESTION_REASK,
    REPAIR_QUESTION,
    REPAIR_SUGGESTION_REASK,
    WORK_CATEGORY_REASK,
    is_agreement,
    is_inspection_suggestion,
    is_repair_suggestion,
    is_short_yes_or_no,
    is_work_category_question,
)

UNCLEAR_REPLY_PREFIX = "말씀하신 내용을 제가 잘 이해하지 못했어요."
_HEATING_QUESTION_TEXT = "방이 따뜻해지지 않는군요. 난방만 안 되나요, 아니면 온수도 안 나오나요?"
HEATING_PHOTO_REQUEST = (
    "조절기 표시창이나 보일러 라벨 사진이 있으면 +로 함께 보내 주세요. 사진 없이도 괜찮아요."
)
HEATING_QUESTION = f"{_HEATING_QUESTION_TEXT}\n{HEATING_PHOTO_REQUEST}"
PHOTO_HELP = "사진 전송에 동의하셨다면 입력창 왼쪽 + 버튼으로 보내 주세요. 글로만 접수해도 돼요."
PHOTO_QUESTION = re.compile(
    r"(?:지금)?(?:보일러)?(?:조절기|표시창|라벨)?사진(?:을|도|은)?"
    r"(?:어떻게)?(?:보내|첨부해|올려|찍어보내|보여드리|보여드려)"
    r"(?:도|면|야|드려도|드리면|드릴)?(?:되나요|돼요|될까요|까요|나요|할까요|죠)[.?!~？]*$"
)
GENERAL_REASK = (
    "지금 보일러에 어떤 문제가 있는지, 또는 어떤 도움을 받고 싶으신지 한 번만 더 알려 주시겠어요?"
)
# 12/17 QA: 접수를 그만두겠다는 말에 증상을 계속 묻지 않고, 예약이 잡히지 않는다고 알려 준다.
QUIT_REPLY = (
    "알겠어요. 접수는 여기서 멈출게요. 연락처와 주소를 남기지 않으시면 방문 예약은 잡히지 않아요. "
    "다시 필요하시면 언제든 이 채팅에 말씀해 주세요."
)
THANKS_REPLY = "도움이 되었다니 다행이에요."
CONTACT_IN_CHAT_REPLY = (
    "연락처와 주소는 채팅 말고 접수 화면에 남겨 주세요. 그래야 방문 가능한 시간을 고를 수 있어요."
)
_QUIT = re.compile(
    r"(?:아|어|음|에이|그냥|이제|그럼|됐어요|됐습니다|됐고|괜찮아요)*"
    r"(?:접수|상담|예약|신청|문의)?(?:은|는|을|를|도)?"
    r"(?:취소(?:할게요|할래요|해주세요|해줘|하고싶어요|합니다|할게)|"
    r"안할(?:래요|게요|래|게|께요)|그만(?:할게요|할래요|둘게요|하겠습니다)|"
    r"됐어요|됐습니다|필요없어요|필요없습니다)"
)
_THANKS = re.compile(
    r"(?:네|넵|예|아|오|와|넹)?(?:정말|너무|진짜|친절하게)?"
    r"(?:감사(?:합니다|해요|드려요|드립니다|요)?|고맙(?:습니다|네요)|고마워요?|"
    r"수고(?:하세요|하셨어요|많으세요|많으십니다))"
)
_PHONE = re.compile(r"01[016789]-?\d{3,4}-?\d{4}")
_ADDRESS = re.compile(r"[가-힣]+(?:시|구|군)\s*[가-힣0-9]+(?:동|로|길|읍|면|리)\s*\d")
UNCLEAR_ESCALATION_REPLY = (
    "글로 설명하기 어려우시면 사장님이 직접 확인해 드릴게요. "
    "지금까지 남겨 주신 내용은 사장님께 전달했어요."
)

# 뜻 없이 되묻거나 감탄만 한 짧은 말. 띄어쓰기를 지운 전체 문장과 맞춘다.
_UNCLEAR = re.compile(
    r"(?:엥|에\?|잉|읭|헐|음+|어+\?|"
    r"뭐|뭐요|뭐라고요?|뭐라구요?|뭔데요?|뭔소리|뭔소리예요|뭔말이에요|무슨말이에요|무슨말|무슨소리|"
    r"(?:네|예|응)[?？]|"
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
        and (
            strip_cost_reply(previous.content).startswith(UNCLEAR_REPLY_PREFIX)
            or strip_cost_reply(previous.content) == REPAIR_SUGGESTION_REASK
        )
    )


def is_heating_question(content: str) -> bool:
    # 안내 추가 전의 저장된 질문과 사진 안내가 별도 문단인 질문도 이어서 처리한다.
    question = content.strip().removesuffix(HEATING_PHOTO_REQUEST).rstrip()
    return question.endswith(_HEATING_QUESTION_TEXT)


def reask_question(previous: Message | None) -> str:
    """앞 질문에 맞춰 다시 물을 문장을 고른다."""
    content = previous.content if previous is not None and previous.sender == "AI" else ""
    if is_repair_suggestion(content):
        return REPAIR_SUGGESTION_REASK
    if is_heating_question(content):
        return HEATING_QUESTION
    if content.endswith(REPAIR_QUESTION):
        return REPAIR_QUESTION
    if is_inspection_suggestion(content):
        return INSPECTION_SUGGESTION_REASK
    if is_work_category_question(content):
        return WORK_CATEGORY_REASK
    return GENERAL_REASK


def schedule_note(text: str) -> str | None:
    """일정 안내 뒤 고맙다는 말·채팅에 적은 연락처에 붙일 한마디.

    접수 이동 창이 다시 뜨도록 일정 안내(CHECK_SCHEDULE) 앞에 붙여 쓴다.
    """
    compact = re.sub(r"\s+", "", text).rstrip(".?!~？")
    if _THANKS.fullmatch(re.sub(r"[~!.?？^ㅎㅋ♡❤😊🙏]+$", "", compact)):
        return THANKS_REPLY
    if _PHONE.search(compact) or _ADDRESS.search(text):
        return CONTACT_IN_CHAT_REPLY
    return None


def intake_help(
    text: str, previous: Message | None, automatic: bool, *, schedule_ready: bool
) -> str | None:
    """별도 질문만 온 경우에 한정한다. 증상·위험 신고·직접 연결 요청이 섞이면 일반 분석한다."""
    compact = re.sub(r"\s+", "", text).rstrip(".?!~？")
    last = previous.content if previous and previous.sender == "AI" else ""
    if is_cost_question(text):
        return "정확한 비용은 사장님이 보일러 상태와 필요한 작업을 확인한 뒤 안내해 드려요."
    # 네/아니요를 묻는 제안 뒤의 '안 할래요'는 제안 거절이므로 기존 흐름에서 판단한다.
    # '접수 취소할게요'처럼 접수 자체를 그만두는 말은 제안 뒤에도 그만두기로 본다.
    # '됐어요'·'필요없어요'만으로는 그만두기로 보지 않음: 사진을 보낸 뒤
    # "됐어요"(보냈어요)처럼 다른 뜻일 수 있어서, 무엇을 그만두는지나
    # '취소·그만·안 할래요'가 함께 있을 때만 멈춤.
    if _QUIT.fullmatch(re.sub(r"[~!.?？^ㅠㅜ]+$", "", compact)) and (
        re.search(r"취소|그만|접수|상담|예약|신청|문의", compact)
        or (
            "안할" in compact and not (is_repair_suggestion(last) or is_inspection_suggestion(last))
        )
    ):
        return QUIT_REPLY
    if (
        not schedule_ready
        and re.fullmatch(
            r"(?:방문|예약|수리|출장)?(?:오늘|내일|모레|이번주|다음주|주말|[월화수목금토일]요일)?"
            r"(?:오전|오후|저녁|아침|언제|몇시)?(?:\d{1,2}시)?(?:에도|에|도|쯤|은|는)?"
            r"(?:방문|예약|수리|출장|방문예약)?(?:이|은|도)?"
            r"(?:되나요|될까요|가능해요|가능한가요|가능하신가요|가능할까요|오시나요|오실수있나요)",
            compact,
        )
        and re.search(r"오늘|내일|모레|주|요일|오전|오후|저녁|아침|시|언제|방문|예약|출장", compact)
    ):
        return (
            "접수 화면에서 연락처와 주소를 입력하면 방문 가능한 시간을 고를 수 있어요."
            if automatic
            else "방문 가능한 시간은 사장님이 일정을 확인한 뒤 안내해 드려요."
        )
    if re.fullmatch(
        r"(?:지금)?(?:조절기|보일러)?사진(?:이|은|을)?"
        r"(?:없(?:이도?|는데도?|어도|어요|습니다)|못보내(?:는데|도)|안보내도)"
        r"(?:그냥|접수|상담)?(?:가능한가요|가능해요|되나요|될까요|괜찮(?:나요|을까요|아요))?",
        compact,
    ):
        return "사진이 없어도 괜찮아요. 글로만 접수할 수 있어요."
    if PHOTO_QUESTION.fullmatch(compact):
        return PHOTO_HELP
    if re.fullmatch(
        r"(?:모델명?(?:은|이)?맞(?:는데|고|아요)[,.]?)?(?:오류|에러)코드(?:만|가|는|이)?"
        r"(?:달라요|달라|다른데요|틀렸어요|잘못됐어요|잘못읽었어요|아니에요)",
        compact,
    ):
        return "접수 화면의 ‘보일러·증상’ 옆 ‘추가·수정’을 눌러 정확한 오류코드를 입력해 주세요."
    if (
        "사진에서 이렇게 읽었어요." in last
        and (
            is_work_category_question(last)
            or ("맞" in compact and (is_repair_suggestion(last) or is_inspection_suggestion(last)))
        )
        and is_agreement(text)
    ):
        return "사진 내용을 확인해 주셔서 감사해요."
    return None
