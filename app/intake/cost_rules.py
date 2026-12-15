"""비용 문의를 작업 선택과 구분한다. 금액을 추정하거나 견적을 생성하지 않는다."""

import re

from app.intake.contracts import Message
from app.intake.symptom_rules import is_specific_symptom

COST_QUESTION_REASON = "비용 부가질문에 답하고 현재 상담 단계 유지"
COST_REPLY = "정확한 비용은 보일러 상태와 필요한 작업을 확인한 뒤 사장님이 안내해 드려요."

_COST_TOPIC = re.compile(r"비용|견적|가격|금액|출장비|수리비|점검비|교체비|공임|요금")
_COST_QUERY = re.compile(
    r"얼마|어느정도|알려|궁금|문의|나오|드나|들어|예상|대략|무료|유료|모르|있나|받나"
)
_CLAUSES = re.compile(r"[.!?。！？,，;；\n]+|그런데|그리고|지만")
_WORK_REQUEST = re.compile(
    r"(?:점검|수리|교체|누수)(?:을|를|는|부터|먼저)?"
    r"(?:해주세요|해줘|부탁|원해|원합|받고싶|하고싶)|고쳐|고치"
)
_COST_PREFIX = re.compile(
    r"(?:혹시|그럼|대략|대충|예상|총|보통|방문|보일러|난방|온수|배관|파이프|조절기|"
    r"수리|점검|교체|누수|부품|본체|기판|밸브|의|이|가|은|는|을|를|도|그|이거|그거|아|네)*"
)


def _cost_clause(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    if topic := _COST_TOPIC.search(compact):
        prefix = compact[: topic.start()]
        if not (
            _COST_PREFIX.fullmatch(prefix)
            or is_specific_symptom(prefix)
            or _WORK_REQUEST.search(prefix)
        ):
            return False
        return bool(
            _COST_QUERY.search(compact)
            or compact.endswith(("은요", "는요"))
            or re.fullmatch(r"(?:" + _COST_TOPIC.pattern + r")(?:이|가|은|는)?요?", compact)
        )
    return bool(
        re.fullmatch(
            r"(?:대략|대충|보통)?얼마(?:예요|에요|인가요|정도(?:예요|에요|인가요)|나와요)", compact
        )
        or re.fullmatch(
            r"(?:보일러)?(?:점검|수리|방문)(?:은|는|이|가)?(?:무료|유료)(?:인가요|입니까)", compact
        )
    )


def is_cost_question(text: str) -> bool:
    return any(_cost_clause(clause) for clause in _CLAUSES.split(text) if clause.strip())


def without_cost_questions(messages: list[Message]) -> list[Message]:
    """작업 판단에서 비용만 묻는 절을 제외하고 실제 증상·작업 요청은 남긴다."""
    result = []
    for message in messages:
        if message.sender != "CUSTOMER" or not is_cost_question(message.content):
            result.append(message)
            continue
        clauses = []
        start = 0
        for separator in [*_CLAUSES.finditer(message.content), None]:
            end = separator.start() if separator else len(message.content)
            clause = message.content[start:end]
            next_start = separator.end() if separator else end
            if clause.strip() and (
                not _cost_clause(clause)
                or is_specific_symptom(clause)
                or _WORK_REQUEST.search(re.sub(r"\s+", "", clause))
            ):
                # '네?'의 물음표를 없애 동의로 바꾸지 않도록 구두점도 보존한다.
                clauses.append(message.content[start:next_start])
            start = next_start
        if clauses:
            result.append(message.model_copy(update={"content": "".join(clauses).strip()}))
    return result


def strip_cost_reply(content: str) -> str:
    """비용 안내를 반복하거나 후속 답변을 판단할 때 원래 질문만 사용한다."""
    if content.startswith(COST_REPLY):
        return content[len(COST_REPLY) :].lstrip()
    return content
