"""고객의 명시적인 사람 연결·전화 회신 요청을 확인하는 최소 규칙.

LLM의 ASK_OWNER/CALLBACK 분류만으로 이관하지 않는다.
사진·매뉴얼·예약 판단은 여기서 수행하지 않는다.
"""

import re

from app.intake.contracts import IntentEvidence

# 근거의 존재뿐 아니라 해당 절이 새 연결 요청인지 확인한다. 부정·과거
# 설명은 보수적으로 제외하고, 다른 절의 명시적인 요청은 계속 확인한다.
_CLAUSE_BREAK = re.compile(r"[.!?。！？,，;；\n]+|하지만|그런데|대신|다만|는데|지만|(?<=말고)")
_REFUSAL = re.compile(
    r"하지마|주지마|하지말|주지말|말아|말았|필요없|원하지않|원치않|싫|사양|거절|"
    r"요청한적없|부탁한적없|하지않|주지않|드리지않|말고|"
    r"안해|안주|안받|않아도|않으셔도|필요하지않|싶지않|싶진않|안하고파|하고프지않"
)
_PAST_OR_REPORT = re.compile(
    r"했|했었|하셨|해주셨|해줬|주셨|주었|받았|드렸|해주신|"
    r"(?:통화|전화|연락|회신|연결|부탁|요청)한적|전화온|연락온|"
    r"요청하셨|부탁하셨|라고(?:하셨|말|적|써)|예문|문구"
)
_CURRENT_WISH = re.compile(
    r"(?:했(?:었)?|하셨|해주셨|해줬|주셨|주었|받았|드렸)으면"
    r"(?:좋겠|좋을것같|해요|합니다|해$|요$)"
)
_REQUEST = re.compile(
    r"하고싶|받고싶|부탁|요청|원해|원합|원하|바랍|해줘|해주|주세|주시|주실|"
    r"가능(?:할|한|해|합)|할수있|될까요|해도될|"
    # 12/17 QA: '사람이랑 얘기할래요'
    r"할래|하고파"
)
_OWNER_TOPIC = re.compile(r"사장님|담당자|상담원|상담사|직원|사람|직접")
# '상담사·상담원'의 '상담'은 연결 동작이 아니다.
_CONTACT_ACTION = re.compile(r"연결|상담(?![사원])|통화|대화|얘기|이야기|바꿔|바꾸어|전화(?!번호)")
# 12/17: '안 할래요'는 바로 앞 연결 동작만 거절한다. '연결해 주시고 수리는 안 할래요'는 연결 요청.
_CONTACT_REFUSAL = re.compile(
    r"(?:연결|상담|통화|대화|얘기|이야기|전화)(?:은|는|도|까지)?(?:더)?안할(?:래|게|께)"
)
_CALLBACK_TOPIC = re.compile(r"전화(?!번호)|연락(?!처|번호)|회신|콜백")
_WORK_UNCERTAINTY = re.compile(r"잘모르|모르겠|판단(?:하기|이)?어려")
_UNCERTAINTY_TOPIC = re.compile(
    r"(?P<reference>모델명|모델|제조사|브랜드|제품명|오류코드|에러코드|보일러종류|연식)|"
    r"(?P<work>작업|점검|수리|교체|누수)"
)
_REVIEW_PERSON = re.compile(r"사장님|담당자|기사님|전문가")
_REVIEW_ACTION = re.compile(r"확인|판단|봐주|봐줘|보아주|살펴|점검")
_VISIT_ACTION = re.compile(r"방문|와서|와주|와줘|오셔서")
_SYMPTOM_CONNECTIVE = re.compile(
    r"(?:온수|난방|물|전원|전기|화면|불)(?:이|가|은|는|도|만)?"
    r"(?:전혀|계속|갑자기|아예|잘|아직|제대로)*안(?:나|들어)와서$"
)
_VISIT_CANCELLATION = re.compile(r"취소|오지마|오지말|오시지마|오시지말")


def is_cost_question(text: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:보일러)?(?:출장|방문|수리|점검|교체)?(?:비용|비|요금|가격|견적)(?:이|은|는|가|도)?"
            r"(?:(?:얼마(?:정도)?|어떻게|따로|좀)?(?:나오나요|드나요|드려요|들어요|나와요|인가요|"
            r"일까요|예요|에요|죠|되나요|있나요|궁금해요|알수있나요|알려주세요|요)?)",
            re.sub(r"\s+", "", text).rstrip(".?!~？"),
        )
    )


def has_work_uncertainty(message: str) -> bool:
    """참고정보를 모르는 설명과 작업 판단을 못 하는 설명을 구분한다."""
    for clause in _CLAUSE_BREAK.split(re.sub(r"\s+", "", message)):
        for uncertainty in _WORK_UNCERTAINTY.finditer(clause):
            topics = list(_UNCERTAINTY_TOPIC.finditer(clause[: uncertainty.start()]))
            # 대상이 생략된 '잘 모르겠어요'는 작업 질문에 대한 답일 수 있다.
            if not topics or topics[-1].lastgroup == "work":
                return True
    return False


def _has_visit_action(compact: str) -> bool:
    # '아무나 와서'·'안으로 들어와서'는 살리고, 고장 대상에 이어진 부정 연결 어미만 제외한다.
    return any(
        match.group() != "와서" or not _SYMPTOM_CONNECTIVE.search(compact[: match.end()])
        for match in _VISIT_ACTION.finditer(compact)
    )


def _is_request(clause: str, intent: str, *, latest_message: str) -> bool:
    compact = re.sub(r"\s+", "", clause)
    # '해주셨으면 해요'의 희망 어미만 과거 판정에서 제외한다. 주변의 과거·인용은 유지한다.
    if _REFUSAL.search(compact) or _PAST_OR_REPORT.search(_CURRENT_WISH.sub("", compact)):
        return False
    if not (_REQUEST.search(compact) or _CURRENT_WISH.search(compact)):
        return False
    if intent == "ASK_OWNER":
        if _CONTACT_REFUSAL.search(compact):
            return False
        if _OWNER_TOPIC.search(compact) and _CONTACT_ACTION.search(compact):
            return True
        # 방문·수리 요청 자체와 구분한다. 같은 최신 메시지에서 판단을 사람에게 맡길 때만 이관한다.
        return bool(
            has_work_uncertainty(latest_message)
            and not _VISIT_CANCELLATION.search(compact)
            and (_REVIEW_PERSON.search(compact) or _has_visit_action(compact))
            and _REVIEW_ACTION.search(compact)
        )
    if intent == "BOOK":
        return bool(_has_visit_action(compact) and not _VISIT_CANCELLATION.search(compact))
    return intent == "CALLBACK" and bool(_CALLBACK_TOPIC.search(compact))


def requests_visit(message: str) -> bool:
    """방문 희망을 찾되, 거절·과거 설명을 새 방문 요청으로 사용하지 않는다."""
    return any(
        _is_request(clause, "BOOK", latest_message=message)
        for clause in _CLAUSE_BREAK.split(message)
    )


def intent_evidence_matches(
    evidence: IntentEvidence | None, latest_message: str, message_id: int | None
) -> bool:
    return bool(
        evidence is not None
        and evidence.messageId == message_id
        and evidence.observedText.strip()
        and evidence.observedText in latest_message
    )


def intent_evidence_supports(
    model_intent: str,
    evidence: IntentEvidence | None,
    latest_message: str,
    message_id: int | None,
) -> bool:
    if not intent_evidence_matches(evidence, latest_message, message_id):
        return False
    return any(
        (evidence.observedText in clause or clause in evidence.observedText)
        and _is_request(clause, model_intent, latest_message=latest_message)
        for part in _CLAUSE_BREAK.split(latest_message)
        if (clause := part.strip())
    )


def normalize_customer_intent(
    model_intent: str,
    latest_message: str,
    *,
    has_observations: bool,
    evidence: IntentEvidence | None = None,
    message_id: int | None = None,
) -> str:
    """명시 요청만 이관 의도로 인정하고, 근거 없는 모델 예측은 일반 상담으로 돌린다.

    별도 고객 버튼/핸드오프 상태는 Spring의 별도 API가 처리한다.
    """
    if model_intent in {"ASK_OWNER", "CALLBACK"} and intent_evidence_supports(
        model_intent, evidence, latest_message, message_id
    ):
        return model_intent
    # 모델의 근거가 없거나 거절/과거 설명일 때도, 별도의 명시 요청은 놓치지 않는다.
    for clause in _CLAUSE_BREAK.split(latest_message):
        if _is_request(clause, "ASK_OWNER", latest_message=latest_message):
            return "ASK_OWNER"
        if _is_request(clause, "CALLBACK", latest_message=latest_message):
            return "CALLBACK"
    if model_intent in {"ASK_OWNER", "CALLBACK"}:
        return "ANSWER" if has_observations else "OTHER"
    return model_intent
