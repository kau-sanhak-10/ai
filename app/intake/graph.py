"""DS-05 문의 1회 분석: 8개 Node, 조건부 Edge, 무상태 실행.

Spring DB가 유일한 원본이다. Graph의 State는 요청 동안만 존재한다.
이미지/매뉴얼 모듈 교체는 Node 연결을 변경하지 않는다.
멀티턴에서는 같은 근거의 재추출과 증상의 표기 차이로 확인값을 재질문하지 않는다.
"""

from __future__ import annotations

import asyncio
import inspect
import operator
import re
from collections.abc import Callable
from functools import wraps
from itertools import takewhile
from typing import Annotated, TypedDict, cast

from langgraph.graph import END, START, StateGraph

from app.common.response import AnalysisStage
from app.intake.context import PROMPT_VERSION, is_explicit_correction
from app.intake.contracts import (
    AnalyzeRequest,
    AnalyzeResult,
    CategoryDecision,
    Conflict,
    ConflictCandidate,
    Evidence,
    Fact,
    IntentEvidence,
    Interpretation,
    ManualHit,
    Message,
    NextAction,
    Photo,
    PhotoGuidance,
    RawObservation,
    Reply,
    Safety,
    Understanding,
    Usage,
)
from app.intake.cost_rules import (
    COST_QUESTION_REASON,
    COST_REPLY,
    is_cost_question,
    strip_cost_reply,
    without_cost_questions,
)
from app.intake.intent_rules import intent_evidence_supports, normalize_customer_intent
from app.intake.manual_guide import (
    ASK_OWNER,
    Guide,
    error_code_guide,
    symptom_guide,
    without_sent,
)
from app.intake.off_topic_rules import (
    OFF_TOPIC_REASON,
    OFF_TOPIC_REPLY,
    is_off_topic,
    redirect_question,
)
from app.intake.providers import AsyncExtractionProvider, ExtractionProvider
from app.intake.rules import IntakeRules
from app.intake.service_scope_rules import (
    UNSUPPORTED_SERVICE_REASON,
    UNSUPPORTED_SERVICE_REPLY,
    boiler_service_messages,
    boiler_service_observations,
    has_other_equipment,
    is_unsupported_service,
)
from app.intake.symptom_rules import (
    GAS_LEAK_REASON,
    GREETING,
    asked_symptom_change,
    heating_answer,
    heating_complaint,
    is_specific_symptom,
    merge_symptoms,
    pipe_noise_target,
    reports_possible_gas_leak,
    symptom_change_question,
    symptom_summary,
    symptoms_contradict,
)
from app.intake.unclear_rules import (
    HEATING_PHOTO_REQUEST,
    HEATING_QUESTION,
    PHOTO_HELP,
    PHOTO_QUESTION,
    QUIT_REPLY,
    UNCLEAR_ESCALATION_REPLY,
    UNCLEAR_REPLY_PREFIX,
    follows_unclear_reask,
    intake_help,
    is_heating_question,
    is_unclear_reply,
    latest_customer_and_previous_reply,
    reask_question,
    schedule_note,
)
from app.intake.work_category_rules import (
    INSPECTION_REPAIR_QUESTION,
    INSPECTION_SUGGESTION,
    PIPE_NOISE_PHOTO_REQUEST,
    PIPE_NOISE_WORK_QUESTION,
    REPAIR_QUESTION,
    REPAIR_SUGGESTION,
    VISIT_PURPOSE_QUESTION,
    WORK_CATEGORY_QUESTION,
    WORK_CATEGORY_RETRY_QUESTIONS,
    WorkCategoryFollowup,
    inspection_repair_followup,
    inspection_suggestion_followup,
    is_agreement,
    is_inspection_suggestion,
    is_repair_suggestion,
    is_work_category_question,
    normalize_work_category,
    requests_non_repair_work,
    visit_purpose_followup,
)

UNCLEAR_REASK_REASON = "고객 답변을 이해하지 못해 앞 질문을 쉽게 다시 물음"
PHOTO_ONLY_REASON = "사진만 보낸 경우 앞 질문 유지"
GREETING_REASON = "첫 인사에 답하고 증상 안내"
UNCLEAR_ESCALATION_REASON = "고객 답변을 두 번 연속 이해하지 못함"
WORK_UNRESOLVED_REASON = "작업 유형을 끝내 확인할 수 없음"
WORK_OWNER_CHECK_REASON = "방문 또는 점검·수리 요청의 작업 판단은 사장님 확인 필요"
AUTO_BOOKING_OFF_REASON = "업체의 자동 예약이 비활성화되어 사장님 확인 필요"

# 사장님 확인으로 넘길 때 고객에게 다음에 무슨 일이 일어나는지 알려 준다.
# 12/17 QA: 교체·설치·이전 설치·배관 청소처럼 고장이 아닌 요청에 고장 증상을 묻지 않는다.
NON_REPAIR_WORK_REASON = "고장 수리가 아닌 작업 요청은 사장님 확인 필요"
NON_REPAIR_WORK_REPLY = (
    "교체나 설치처럼 고장 수리가 아닌 작업은 사장님이 직접 확인하고 안내해 드려요. "
    "지금까지 말씀하신 내용은 저장됐고, 사장님이 보고 연락드릴 거예요."
)
WORK_ESCALATION_REPLY = (
    "작업 종류는 사장님이 확인해서 정해 드릴게요. "
    "지금까지 말씀하신 내용은 저장됐고, 사장님이 보고 연락드릴 거예요."
)
AUTO_BOOKING_OFF_REPLY = (
    "접수 내용을 사장님께 전달했어요. 방문 일정은 사장님이 확인 후 안내해 드려요."
)
OWNER_INTAKE_GUIDANCE = (
    "오른쪽 상단의 ‘접수’를 눌러 방문정보를 입력하고 예약 접수를 마무리해 주세요. "
    "사장님이 내용을 확인한 뒤 연락드릴 거예요."
)
SCHEDULE_READY_REPLY = (
    "접수에 필요한 내용은 다 받았어요. 방문정보 입력 화면으로 넘어갈게요. "
    "연락처와 주소를 남기시면 비어 있는 방문 시간을 고를 수 있어요."
)
SCHEDULE_REPEAT_REPLY = (
    "방문 시간은 채팅으로 정하지 않아요. 오른쪽 위 '접수' 버튼에서 연락처와 주소를 남기시면 "
    "비어 있는 시간 중에서 고를 수 있어요. 접수 내용을 바꾸고 싶으시면 말씀해 주세요."
)
SCHEDULE_PROCEED_REPLY = "오른쪽 위 ‘접수’를 눌러 진행해 주세요."
# 12/17 QA: 일정 안내 뒤 고객이 증상·오류코드를 더 말하면 받았다고 알려 준다.
SCHEDULE_UPDATED_REPLY = f"말씀하신 내용을 접수 정보에 반영했어요. {SCHEDULE_PROCEED_REPLY}"
# 이미 일정 안내를 했으면 같은 문장을 되풀이하지 않는다 (예전 문장 포함)
_SCHEDULE_REPLIES = (
    SCHEDULE_READY_REPLY,
    SCHEDULE_REPEAT_REPLY,
    SCHEDULE_PROCEED_REPLY,
    "접수된 정보를 바탕으로 방문 가능한 시간을 확인해 주세요.",
)
OWNER_CHECK_REPLY = "이 부분은 사장님 확인이 필요해서 전달해 두었어요. 확인되면 안내해 드릴게요."


def _answered_photo_only(messages: list[Message], reply: Message) -> bool:
    """reply 바로 앞 고객 메시지들이 글 없이 사진만이었는지."""
    index = next(i for i, m in enumerate(messages) if m is reply)
    block = list(takewhile(lambda m: m.sender == "CUSTOMER", reversed(messages[:index])))
    return bool(block) and not any(m.content.strip() for m in block)


class IntakeState(TypedDict, total=False):
    request: AnalyzeRequest
    stage: str
    observations: Annotated[list[RawObservation], operator.add]
    intent: str
    intentEvidence: IntentEvidence | None
    offTopic: bool
    costQuestion: bool
    costOnly: bool
    unsupportedService: bool
    mixedService: bool
    analyzedPhotoIds: list[int]
    photoGuidance: list[PhotoGuidance]
    workCategory: CategoryDecision
    workCategoryFollowup: WorkCategoryFollowup | None
    helpReply: str | None
    scheduleNote: str | None
    safety: Safety
    facts: list[Fact]
    conflicts: list[Conflict]
    nextAction: NextAction | None
    manualHits: list[ManualHit]
    interpretations: list[Interpretation]
    reply: Reply
    result: AnalyzeResult


ManualSearch = Callable[[str, str | None, str | None], list[ManualHit]]


def no_manual_results(query: str, manufacturer: str | None, model: str | None) -> list[ManualHit]:
    """자료 연동 전에는 검색 결과가 없다고 명시한다. 절대 출처를 만들어내지 않는다."""
    return []


def effective_fields(state: IntakeState) -> dict[str, str]:
    """DB의 현재 확인값을 기준으로 이번 요청의 비충돌 새 사실만 반영한 읽기 전용 뷰."""
    result = {
        field.fieldKey: field.value
        for field in state["request"].fields
        if field.status == "CONFIRMED"
        and field.value is not None
        and (
            field.fieldKey != "symptom"
            or field.source == "OWNER"
            or is_specific_symptom(field.value)
        )
    }
    owners = {f.fieldKey for f in state["request"].fields if f.source == "OWNER"}
    conflicted = {conflict.fieldKey for conflict in state.get("conflicts", [])}
    for fact in state.get("facts", []):
        if fact.fieldKey not in owners and fact.status == "UNCONFIRMED":
            result.pop(fact.fieldKey, None)
        if (
            fact.fieldKey not in owners
            and fact.fieldKey not in conflicted
            and fact.status == "CONFIRMED"
            and fact.value is not None
        ):
            result[fact.fieldKey] = fact.value
    for field in conflicted:
        result.pop(field, None)
    return result


# 설명서 안내를 이미 보낸 뒤 같은 내용을 다시 물을 때(근거가 없다고 하지 않는다)
GUIDE_ALREADY_SENT_REPLY = (
    f"앞에서 설명서 내용을 안내해 드렸어요. 안내대로 해 봐도 안 되면 {ASK_OWNER}"
)


def manual_guide_for(state: IntakeState) -> Guide | None:
    """설명서 안내 중 아직 보내지 않은 부분. 이미 다 보냈으면 None."""
    guide = _manual_guide(state)
    if guide is None:
        return None
    sent = [m.content for m in state["request"].messages if m.sender == "AI"]
    return without_sent(guide, sent)


def _manual_guide(state: IntakeState) -> Guide | None:
    """확인된 모델·오류코드(없으면 증상)로 설명서 안내를 찾는다.

    - 안전 문제가 남아 있으면(가스 냄새·연기 등, safety.flag) 고객 조치 안내를 붙이지 않는다.
    - 업체가 하지 않는 작업이면 붙이지 않는다.
    - 오류코드가 확인됐는데 표에 없으면 증상 안내로 대신하지 않는다.
    이미 보냈는지는 보지 않는다(manual_guide_for가 거른다).
    """
    req = state["request"]
    action = state.get("nextAction")
    if (
        req.handlerMode != "AI"
        or action is None
        or action.action == "UNSERVICEABLE"
        or state.get("unsupportedService")
    ):
        return None
    safety = state["safety"]
    if safety.flag or GAS_LEAK_REASON in safety.reasons:
        return None
    category = state.get("workCategory")
    if (
        category is not None
        and category.status == "CONFIRMED"
        and category.value is not None
        and category.value not in req.business.activeWorkCategories
    ):
        return None
    fields = effective_fields(state)
    manufacturer, model = fields.get("manufacturer"), fields.get("model")
    code = fields.get("error_code")
    guide = (
        error_code_guide(manufacturer, model, code)
        if code
        else symptom_guide(manufacturer, model, fields.get("symptom"))
    )
    return guide


def guide_interpretation(guide: Guide) -> Interpretation:
    return Interpretation(
        kind="ERROR_CODE_TABLE",
        text=guide.text,
        reference={
            "model": guide.model,
            "sources": ", ".join(
                f"{r.sourceFile} p.{r.printedPage or r.pdfPage}" for r in guide.references
            ),
        },
    )


def _updated_by(state: IntakeState, message: Message) -> bool:
    """이번 고객 말에서 저장된 값과 다른 확인된 값을 새로 얻었는지."""
    saved = {f.fieldKey: f.value for f in state["request"].fields}
    return any(
        fact.status == "CONFIRMED"
        and fact.evidence.messageId == message.messageId
        and fact.value != saved.get(fact.fieldKey)
        for fact in state.get("facts", [])
    )


def validate_schedule_handoff(
    request: AnalyzeRequest, result: AnalyzeResult, rules: IntakeRules
) -> None:
    """반환 직전 현재 요청의 예약 진입 조건을 확인한다. DB 최신성은 Spring이 검사한다."""
    if result.nextAction.action != "CHECK_SCHEDULE":
        return
    if request.handlerMode != "AI":
        raise ValueError("사장님 응대 중에는 자동 예약 연결 불가")
    if request.safetyFlag:
        raise ValueError("저장된 안전 미해결 시 자동 예약 연결 불가")
    if not request.business.autoBookingEnabled:
        raise ValueError("자동 예약 비활성화 시 자동 예약 연결 불가")
    if result.workCategory.value not in request.business.activeWorkCategories:
        raise ValueError("업체가 제공하지 않는 작업은 자동 예약 연결 불가")
    required = rules.required_fields(result.workCategory.value)
    effective = effective_fields(
        {"request": request, "facts": result.facts, "conflicts": result.conflicts}
    )
    if any(not effective.get(key) for key in required):
        raise ValueError("필수정보 확인 전 자동 예약 연결 불가")
    # 10/26 기준: 참고정보 충돌만 남은 경우 진행하며 Spring이 업무 조건을 최종 검사한다.
    if any(
        conflict.fieldKey in required or conflict.fieldKey not in rules.referenceFields
        for conflict in result.conflicts
    ):
        raise ValueError("필수정보 충돌 해결 전 자동 예약 연결 불가")


def build_workflow(
    provider: ExtractionProvider,
    rules: IntakeRules,
    *,
    manual_search: ManualSearch = no_manual_results,
    asynchronous: bool = False,
    manual_version: str | None = None,
    on_stage: Callable[[AnalysisStage], None] | None = None,
):
    """요청별 의존성만 주입한다. checkpointer, 예약·이관 실행 도구는 사용하지 않는다."""

    def message_update(state: IntakeState, raw: Understanding) -> dict:
        customer_messages = [m for m in state["request"].messages if m.sender == "CUSTOMER"]
        if not customer_messages:
            return {
                "stage": "EXTRACT",
                "observations": [],
                "intent": "OTHER",
                "workCategory": CategoryDecision(value=None, status="UNCONFIRMED"),
                "safety": Safety(flag=state["request"].safetyFlag, reasons=[]),
            }
        latest = customer_messages[-1]
        # 새 사진이나 후속 문장이 먼저 저장돼도 미응답 안전 신고를 놓치지 않는다.
        unanswered = takewhile(
            lambda m: m.sender == "CUSTOMER", reversed(state["request"].messages)
        )
        gas_report = any(reports_possible_gas_leak(message.content) for message in unanswered)
        safety_reasons = [reason for reason in raw.safety.reasons if reason != GAS_LEAK_REASON]
        if gas_report:
            safety_reasons.append(GAS_LEAK_REASON)
        intent = normalize_customer_intent(
            raw.intent,
            latest.content,
            has_observations=bool(raw.observations),
            evidence=raw.intentEvidence,
            message_id=latest.messageId,
        )
        cost_question = is_cost_question(latest.content)
        unsupported = is_unsupported_service(state["request"], raw)
        domain_messages = boiler_service_messages(
            state["request"].messages, latest.messageId if unsupported else None
        )
        messages = without_cost_questions(domain_messages)
        request_messages = state["request"].messages
        _, previous = latest_customer_and_previous_reply(request_messages)
        help_reply = None
        if (
            not unsupported
            and not cost_question
            and (len(request_messages) == 1 or request_messages[-2].sender == "AI")
            and latest == request_messages[-1]
            and not pending_photos(state)
            and not state["request"].safetyFlag
            and not gas_report
            and intent not in {"ASK_OWNER", "CALLBACK"}
        ):
            help_reply = intake_help(
                latest.content,
                previous,
                state["request"].business.autoBookingEnabled,
                schedule_ready=previous is not None
                and previous.content.endswith(_SCHEDULE_REPLIES),
            )
        followup = (
            None
            if unsupported or help_reply
            else (
                inspection_suggestion_followup(messages)
                or inspection_repair_followup(messages)
                or visit_purpose_followup(messages, raw.workCategory)
            )
        )
        if unsupported:
            category = CategoryDecision(value=None, status="UNCONFIRMED")
        elif followup == "INSPECTION_ACCEPTED":
            # 점검 제안에 고객이 동의함: 모델이 대화를 다시 읽어 놓쳐도 점검으로 유지한다.
            category = CategoryDecision(value="INSPECTION", status="CONFIRMED")
        elif followup == "REPAIR_ACCEPTED":
            category = CategoryDecision(value="REPAIR", status="CONFIRMED")
        elif followup is not None:
            category = CategoryDecision(value=None, status="UNCONFIRMED")
        else:
            category = normalize_work_category(raw.workCategory, messages)
        observations = boiler_service_observations(
            raw.observations, state["request"].messages, domain_messages
        )
        symptom = GREETING.sub("", latest.content.strip())
        _, previous = latest_customer_and_previous_reply(messages)
        if not heating_complaint(symptom) and pipe_noise_target(symptom) is None:
            symptom = (
                heating_answer(symptom)
                if previous and previous.sender == "AI" and is_heating_question(previous.content)
                else None
            )
        if symptom:
            # 모델이 생략하거나 다른 말로 요약해도 고객이 직접 쓴 난방 증상을 유지한다.
            observations = [
                item
                for item in observations
                if not (item.fieldKey == "symptom" and item.evidence.messageId == latest.messageId)
            ]
            observations.append(
                RawObservation(
                    fieldKey="symptom",
                    value=symptom,
                    observedText=latest.content,
                    source="CUSTOMER",
                    evidence=Evidence(messageId=latest.messageId),
                )
            )
        return {
            "stage": "EXTRACT",
            "observations": observations,
            "intent": intent,
            "unsupportedService": unsupported,
            "mixedService": not unsupported and has_other_equipment(latest.content),
            "costQuestion": cost_question,
            "costOnly": cost_question
            and not any(m.messageId == latest.messageId for m in messages),
            "offTopic": is_off_topic(state["request"], raw),
            "intentEvidence": raw.intentEvidence
            if intent in {"ASK_OWNER", "CALLBACK"}
            and raw.intent == intent
            and intent_evidence_supports(
                intent, raw.intentEvidence, latest.content, latest.messageId
            )
            else None,
            "workCategory": category,
            "workCategoryFollowup": followup,
            "helpReply": help_reply,
            "scheduleNote": schedule_note(latest.content)
            if previous is not None
            and previous.content.endswith(_SCHEDULE_REPLIES)
            and not help_reply
            and not unsupported
            and not gas_report
            and intent not in {"ASK_OWNER", "CALLBACK"}
            else None,
            "safety": Safety(
                flag=state["request"].safetyFlag or raw.safety.flag or gas_report,
                reasons=safety_reasons,
            ),
        }

    def extract_message(state: IntakeState) -> dict:
        known = message_update(state, Understanding())
        if GAS_LEAK_REASON in known["safety"].reasons or known.get("helpReply"):
            return known
        messages = [
            m for m in state["request"].messages if m.sender == "CUSTOMER" and m.content.strip()
        ]
        if messages and callable(getattr(type(provider), "extract_request", None)):
            raw = provider.extract_request(state["request"])
        else:
            raw = provider.extract_message(messages) if messages else Understanding()
        return message_update(state, raw)

    async def aextract_message(state: IntakeState) -> dict:
        messages = [
            m for m in state["request"].messages if m.sender == "CUSTOMER" and m.content.strip()
        ]
        if messages and callable(getattr(type(provider), "aextract_request", None)):
            raw = await provider.aextract_request(state["request"])
        else:
            raw = (
                await cast(AsyncExtractionProvider, provider).aextract_message(messages)
                if messages
                else Understanding()
            )
        return message_update(state, raw)

    def pending_photos(state: IntakeState) -> list[Photo]:
        processed = set(state["request"].processedPhotoIds)
        return [photo for photo in state["request"].photos if photo.photoId not in processed]

    def skip_photo_analysis(state: IntakeState) -> bool:
        return (
            state["safety"].flag
            or state.get("unsupportedService", False)
            or state["intent"] in {"ASK_OWNER", "CALLBACK"}
            or state.get("workCategoryFollowup") == "OWNER_CHECK"
        )

    def needs_image(state: IntakeState) -> str:
        return (
            "analyze_image"
            if not skip_photo_analysis(state) and pending_photos(state)
            else "merge_facts"
        )

    def image_update(state: IntakeState, outputs: list[tuple[int, Understanding | None]]) -> dict:
        observations = []
        safety_reasons = list(state["safety"].reasons)
        has_safety = state["safety"].flag
        for _, raw in outputs:
            if raw is None:
                continue
            observations.extend(raw.observations)
            if raw.safety.flag:
                has_safety = True
                safety_reasons.extend(raw.safety.reasons)
        return {
            "stage": "EXTRACT",
            "observations": observations,
            "analyzedPhotoIds": [photo_id for photo_id, raw in outputs if raw is not None],
            "photoGuidance": [
                raw.photoGuidance
                for photo_id, raw in outputs
                if raw is not None
                and raw.photoGuidance is not None
                and raw.photoGuidance.photoId == photo_id
            ],
            "safety": Safety(flag=has_safety, reasons=list(dict.fromkeys(safety_reasons))),
        }

    def analyze_image(state: IntakeState) -> dict:
        return image_update(
            state,
            [(photo.photoId, provider.analyze_image(photo)) for photo in pending_photos(state)],
        )

    async def aanalyze_photos(photos: list[Photo]) -> list[tuple[int, Understanding | None]]:
        outputs = []
        for photo in photos:
            raw = await cast(AsyncExtractionProvider, provider).aanalyze_image(photo)
            outputs.append((photo.photoId, raw))
        return outputs

    async def aextract_inputs(state: IntakeState) -> dict:
        known = message_update(state, Understanding())
        if skip_photo_analysis(known) or known.get("helpReply"):
            if known.get("unsupportedService") and not known["safety"].flag:
                return await aextract_message(state)
            return known
        photos = pending_photos(state)
        if not photos:
            return await aextract_message(state)
        # 사진은 함께 시작하지만 텍스트의 안전·이관 결정은 OCR을 기다리지 않는다.
        photo_task = asyncio.create_task(aanalyze_photos(photos))
        try:
            message = await aextract_message(state)
            if skip_photo_analysis(message):
                return message
            outputs = await photo_task
        finally:
            photo_task.cancel()
            await asyncio.gather(photo_task, return_exceptions=True)
        image = image_update({**state, **message}, outputs)
        return {**message, **image, "observations": message["observations"] + image["observations"]}

    def merge_facts(state: IntakeState) -> dict:
        if state.get("unsupportedService"):
            return {"stage": "EXTRACT", "facts": [], "conflicts": []}
        originals = {field.fieldKey: field for field in state["request"].fields}
        groups: dict[str, list[RawObservation]] = {}
        for item in state.get("observations", []):
            groups.setdefault(item.fieldKey, []).append(item)
        facts: list[Fact] = []
        conflicts: list[Conflict] = []
        latest_customer = next(
            (m for m in reversed(state["request"].messages) if m.sender == "CUSTOMER"), None
        )
        message_positions = {
            message.messageId: index for index, message in enumerate(state["request"].messages)
        }
        for field_key, observations in groups.items():
            existing = originals.get(field_key)
            correction = next(
                (
                    item
                    for item in reversed(observations)
                    if item.isCorrection
                    and item.source == "CUSTOMER"
                    and latest_customer is not None
                    and item.evidence.messageId == latest_customer.messageId
                    and item.observedText
                    and item.observedText.strip()
                    and item.observedText in latest_customer.content
                    and is_explicit_correction(latest_customer.content)
                ),
                None,
            )
            # 명시적인 정정은 고객의 이전 설명만 대체한다. 사진·OWNER 값은 계속 비교한다.
            replaces_customer = correction is not None and (
                existing is None or existing.source == "CUSTOMER"
            )
            if replaces_customer:
                observations = [correction] + [v for v in observations if v.source == "PHOTO"]
            existing_confirmed = bool(
                existing
                and not replaces_customer
                and existing.status == "CONFIRMED"
                and existing.value
                and (
                    field_key != "symptom"
                    or existing.source == "OWNER"
                    or is_specific_symptom(existing.value)
                )
            )
            confirmed = [
                v
                for v in observations
                if v.value
                and v.value.strip()
                and not v.unconfirmedReason
                and (field_key != "symptom" or is_specific_symptom(v.value))
            ]
            if existing_confirmed:
                # 과거 발화/사진을 다시 요약한 값은 새 고객 입력이 아니다.
                # 같은 근거의 재추출로 Spring의 확인값과 가짜 충돌을 만들지 않는다.
                confirmed = [
                    item
                    for item in confirmed
                    if not (
                        item.source == existing.source
                        and (
                            (
                                item.source == "CUSTOMER"
                                and existing.messageId is not None
                                and (
                                    item.evidence.messageId == existing.messageId
                                    or (
                                        existing.messageId in message_positions
                                        and item.evidence.messageId in message_positions
                                        and message_positions[item.evidence.messageId]
                                        < message_positions[existing.messageId]
                                    )
                                )
                            )
                            or (
                                item.source == "PHOTO"
                                and existing.photoId is not None
                                and item.evidence.photoId == existing.photoId
                            )
                        )
                    )
                ]
            candidates: list[ConflictCandidate] = []
            if existing_confirmed:
                evidence = None
                if existing.photoId is not None and (
                    existing.source == "PHOTO" or existing.messageId is None
                ):
                    evidence = Evidence(photoId=existing.photoId)
                elif existing.messageId is not None:
                    evidence = Evidence(messageId=existing.messageId)
                candidates.append(
                    ConflictCandidate(
                        value=existing.value,
                        source=existing.source,
                        evidence=evidence,
                    )
                )
            candidates.extend(
                ConflictCandidate(value=item.value, source=item.source, evidence=item.evidence)
                for item in confirmed
            )
            unique = {
                # 증상의 공백·문장 끝 구두점 차이는 의미 충돌이 아니다.
                # 제조사/모델/오류코드의 식별 문자는 그대로 비교한다.
                re.sub(r"\s+", "", v.value).rstrip(".!?。！？").lower()
                if field_key == "symptom"
                else v.value.strip().lower()
                for v in candidates
            }
            # '방이 안 따뜻해요' → '난방이 안 돼요'는 충돌이 아니라 같은 증상의 구체화.
            heating_update = (
                field_key == "symptom"
                and len(unique) > 1
                and all(v.source == "CUSTOMER" and heating_complaint(v.value) for v in candidates)
            )
            # 같은 대상의 소음 재설명만 동등하게 본다. 다른 증상·사진·OWNER 값은 재확인한다.
            noise_targets = (
                {pipe_noise_target(v.value) for v in candidates}
                if field_key == "symptom"
                else set()
            )
            pipe_noise_update = (
                len(unique) > 1
                and len(noise_targets) == 1
                and None not in noise_targets
                and all(v.source == "CUSTOMER" for v in candidates)
            )
            # 12/15: 다른 증상을 더 말하면 충돌이 아니라 증상 추가다('난방 및 온수 안 됨').
            # 앞서 말한 고장이 정상이라고 바로잡는 말이 섞이면 지금처럼 다시 확인한다.
            symptom_added = (
                field_key == "symptom"
                and len(unique) > 1
                and not heating_update
                and not (existing and existing.source == "OWNER")
                and all(v.source == "CUSTOMER" for v in candidates)
                and not symptoms_contradict([v.value for v in candidates])
                and not (
                    latest_customer is not None
                    and (
                        is_explicit_correction(latest_customer.content)
                        or symptoms_contradict(
                            [*(v.value for v in candidates), latest_customer.content]
                        )
                    )
                )
            )
            if len(unique) > 1 and not (heating_update or pipe_noise_update or symptom_added):
                conflicts.append(Conflict(fieldKey=field_key, candidates=candidates))
                # 10/26: 참고정보 충돌로 질문 한도에 도달한 경우만 미확인 제안.
                # OWNER 출처는 AI가 변경할 수 없고, 필수정보 충돌은 계속 차단한다.
                if (
                    field_key in rules.referenceFields
                    and field_key not in rules.required_fields(state["workCategory"].value)
                    and state["request"].askCounts.get(field_key, -1) >= rules.followupLimit
                    and not (existing and existing.source == "OWNER")
                ):
                    latest = confirmed[-1]
                    facts.append(
                        Fact(
                            fieldKey=field_key,
                            value=None,
                            source=latest.source,
                            status="UNCONFIRMED",
                            unconfirmedReason="CONFLICT",
                            evidence=latest.evidence,
                        )
                    )
                continue
            if existing and existing.source == "OWNER":
                # 사장님 수정값은 어떤 AI 출력으로도 덮어쓰지 않는다.
                continue
            if existing_confirmed and not (heating_update or pipe_noise_update or symptom_added):
                continue
            if confirmed:
                item = confirmed[-1]
                value = item.value
                if field_key == "symptom" and not (heating_update or pipe_noise_update):
                    value = merge_symptoms([v.value for v in candidates])
                    if existing_confirmed and existing and value == existing.value:
                        continue
                facts.append(
                    Fact(
                        fieldKey=field_key,
                        value=value,
                        source=item.source,
                        status="CONFIRMED",
                        evidence=item.evidence,
                    )
                )
            else:
                unreadable = next((v for v in reversed(observations) if v.unconfirmedReason), None)
                if unreadable is None and field_key == "symptom":
                    vague = next((v for v in reversed(observations) if v.value), None)
                    if vague is not None:
                        unreadable = vague.model_copy(update={"unconfirmedReason": "NOT_PROVIDED"})
                if unreadable is not None:
                    facts.append(
                        Fact(
                            fieldKey=field_key,
                            value=unreadable.value,
                            source=unreadable.source,
                            status="UNCONFIRMED",
                            unconfirmedReason=unreadable.unconfirmedReason,
                            evidence=unreadable.evidence,
                        )
                    )
        # 12/15: 덕구가 '증상: A → B'로 확인한 뒤 고객이 '네'라고 하면 B로 확정한다.
        latest, previous = latest_customer_and_previous_reply(state["request"].messages)
        changed = (
            asked_symptom_change(previous.content)
            if previous is not None and previous.sender == "AI"
            else None
        )
        symptom_before = originals.get("symptom")
        if (
            changed
            and latest is not None
            and is_agreement(latest.content)
            and not (symptom_before and symptom_before.source == "OWNER")
        ):
            conflicts = [c for c in conflicts if c.fieldKey != "symptom"]
            facts = [f for f in facts if f.fieldKey != "symptom"]
            facts.append(
                Fact(
                    fieldKey="symptom",
                    value=changed,
                    source="CUSTOMER",
                    status="CONFIRMED",
                    evidence=Evidence(messageId=latest.messageId),
                )
            )
        return {"stage": "EXTRACT", "facts": facts, "conflicts": conflicts}

    def check_rules(state: IntakeState) -> dict:
        req = state["request"]
        safety = state["safety"]
        if req.handlerMode != "AI":
            # Spring도 결과 적용 전 handlerMode와 최신 입력을 다시 확인한다.
            raise ValueError("OWNER 모드에서는 AI 자동 분석을 허용하지 않습니다")
        if safety.flag:
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ESCALATE_TO_OWNER",
                    ruleReason="SAFETY",
                    targetFieldKeys=[],
                    reason="안전 문제에 대한 사장님 확인 필요",
                ),
            }
        if state["intent"] in {"ASK_OWNER", "CALLBACK"}:
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ESCALATE_TO_OWNER",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason="고객이 직접 연결 또는 회신을 요청함",
                ),
            }
        if state.get("unsupportedService"):
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ANSWER_SIDE_QUESTION",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason=UNSUPPORTED_SERVICE_REASON,
                ),
            }
        if state.get("costOnly"):
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ANSWER_SIDE_QUESTION",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason=COST_QUESTION_REASON,
                ),
            }
        if state.get("helpReply"):
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ANSWER_SIDE_QUESTION",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason="접수 안내 후 이전 질문 유지",
                ),
            }
        if (
            state.get("offTopic")
            and not state.get("costQuestion")
            and not state.get("scheduleNote")
        ):
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ASK_MORE_INFO",
                    ruleReason="MISSING_FIELD",
                    targetFieldKeys=[],
                    reason=OFF_TOPIC_REASON,
                ),
            }
        if state.get("workCategoryFollowup") == "OWNER_CHECK":
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ESCALATE_TO_OWNER",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason=WORK_OWNER_CHECK_REASON,
                ),
            }
        latest, previous = latest_customer_and_previous_reply(req.messages)
        # 사진은 증상·작업 선택에 대한 대답이 아니다. 연달아 보낸 글이 있으면 함께 판단한다.
        if (
            latest
            and not latest.content.strip()
            and any(p.messageId == latest.messageId for p in pending_photos(state))
            and previous
            and previous.sender == "AI"
            and ("work_category" in req.askCounts or "symptom" in req.askCounts)
            and not previous.content.endswith(_SCHEDULE_REPLIES)
            and not any(
                m.content.strip()
                for m in takewhile(lambda m: m.sender == "CUSTOMER", reversed(req.messages))
            )
            # 같은 질문은 한 번만 그대로 다시 묻는다. 앞 질문도 사진만 받은 뒤 나온 것이면
            # 보통 보완 질문으로 넘겨 askCounts에 세고, 한도에 닿으면 사장님 확인으로 넘긴다.
            and not _answered_photo_only(req.messages, previous)
        ):
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ASK_MORE_INFO",
                    ruleReason="MISSING_FIELD",
                    targetFieldKeys=[],
                    reason=PHOTO_ONLY_REASON,
                ),
            }
        if (
            latest is not None
            and is_unclear_reply(latest.content)
            and not any(photo.messageId == latest.messageId for photo in req.photos)
            # 접수가 끝나 일정 안내를 한 뒤에는 다시 묻지 않고 일정 안내로 돌려보낸다
            and not (previous is not None and previous.content.endswith(_SCHEDULE_REPLIES))
        ):
            if follows_unclear_reask(previous):
                return {
                    "stage": "DECIDE",
                    "nextAction": NextAction(
                        action="ESCALATE_TO_OWNER",
                        ruleReason="LOW_CONFIDENCE",
                        targetFieldKeys=[],
                        reason=UNCLEAR_ESCALATION_REASON,
                    ),
                }
            # 항목 보완 횟수에 넣지 않도록 대상 항목을 비운다.
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ASK_MORE_INFO",
                    ruleReason="MISSING_FIELD",
                    targetFieldKeys=[],
                    reason=UNCLEAR_REASK_REASON,
                ),
            }
        return {"stage": "DECIDE", "nextAction": None}

    def choose_route(state: IntakeState) -> str:
        return "generate_reply" if state.get("nextAction") is not None else "decide_action"

    def decide_action(state: IntakeState) -> dict:
        req = state["request"]
        effective = effective_fields(state)
        category = state["workCategory"]
        # 모델 오분류만으로 상담을 닫지 않는다. Spring의 OWNER_CHECK·알림 경로로 연결한다.
        if (
            category.status == "CONFIRMED"
            and category.value is not None
            and category.value not in req.business.activeWorkCategories
        ):
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ESCALATE_TO_OWNER",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason="추출된 작업 유형과 업체 제공 범위에 대한 사장님 확인 필요",
                ),
            }
        required = rules.required_fields(category.value)
        conflicted = {v.fieldKey for v in state.get("conflicts", [])}
        missing = sorted(f for f in required if not effective.get(f))
        # 업무별 필수정보와 참고정보를 구분해 다음 질문을 선정한다.
        # 알 수 없는 유형의 충돌도 참고정보로 추정하지 않고 안전하게 보류한다.
        blocking_conflicts = sorted(
            key for key in conflicted if key in required or key not in rules.referenceFields
        )
        reference_conflicts = sorted(conflicted - set(blocking_conflicts))
        target = blocking_conflicts[0] if blocking_conflicts else None
        latest_text = next(
            (m.content for m in reversed(req.messages) if m.sender == "CUSTOMER"), ""
        )
        if (
            target is None
            and "symptom" in missing
            and category.status != "CONFIRMED"
            and requests_non_repair_work(latest_text)
        ):
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="COMPLETE",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason=NON_REPAIR_WORK_REASON,
                ),
            }
        if target is None and missing:
            target = missing[0]
        # 필수 증상이 충분한지 확인한 뒤, 참고정보 충돌은 남은 질문 횟수 안에서만 묻는다.
        # 한도를 넘긴 참고정보만으로 ESCALATE_TO_OWNER를 생성하지 않는다.
        if target is None:
            target = next(
                (
                    key
                    for key in reference_conflicts
                    if req.askCounts.get(key, -1) < rules.followupLimit
                ),
                None,
            )
        if target is not None:
            count = req.askCounts.get(target, -1)
            # 첫 인사는 증상 보완 횟수에 포함하지 않는다.
            if (
                target == "symptom"
                and count < 0
                and not req.photos
                and (customers := [m for m in req.messages if m.sender == "CUSTOMER"])
                and all(GREETING.fullmatch(m.content.strip()) for m in customers)
            ):
                action = NextAction(
                    action="ASK_MORE_INFO",
                    ruleReason="MISSING_FIELD",
                    targetFieldKeys=[],
                    reason=GREETING_REASON,
                )
            elif count >= rules.followupLimit:
                action = NextAction(
                    action="ESCALATE_TO_OWNER",
                    ruleReason="LOW_CONFIDENCE",
                    targetFieldKeys=[target],
                    reason="필수정보 또는 정보 충돌 재확인 한도에 도달함",
                )
            else:
                action = NextAction(
                    action="ASK_MORE_INFO",
                    ruleReason="MISSING_FIELD",
                    targetFieldKeys=[target],
                    reason="미확인 또는 충돌 항목 재확인 필요",
                )
            return {"stage": "DECIDE", "nextAction": action}
        # 고객의 작업 유형 선택은 선택적이다. 예약으로 넘기려면 대화에서라도 확인돼야 한다.
        latest_customer = next(
            (m.content for m in reversed(req.messages) if m.sender == "CUSTOMER"), ""
        )
        if state["intent"] == "ANSWER" and any(
            term in latest_customer for term in ("무슨 뜻", "무슨 의미", "설명서", "오류 뜻")
        ):
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ANSWER_SIDE_QUESTION",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason="고객의 매뉴얼 관련 부가질문",
                ),
            }
        if category.status != "CONFIRMED" or category.value is None:
            if (
                heating_complaint(latest_customer)
                and "난방" not in latest_customer
                and "work_category" not in req.askCounts
                and "symptom" not in req.askCounts
            ):
                return {
                    "stage": "DECIDE",
                    "nextAction": NextAction(
                        action="ASK_MORE_INFO",
                        ruleReason="MISSING_FIELD",
                        targetFieldKeys=["symptom"],
                        reason="난방과 온수 불편 구분",
                    ),
                }
            if (
                state.get("workCategoryFollowup") == "SUGGEST_INSPECTION"
                and "INSPECTION" not in req.business.activeWorkCategories
            ):
                # 수리만 가능한 업체에서도 모른다는 답 자체는 수리 동의가 아니다.
                if (
                    req.business.activeWorkCategories == ["REPAIR"]
                    and req.business.autoBookingEnabled
                    and req.askCounts.get("work_category", -1) < rules.followupLimit
                    and not any(
                        m.sender == "AI" and is_repair_suggestion(m.content) for m in req.messages
                    )
                ):
                    return {
                        "stage": "DECIDE",
                        "nextAction": NextAction(
                            action="ASK_MORE_INFO",
                            ruleReason="MISSING_FIELD",
                            targetFieldKeys=["work_category"],
                            reason="수리 방문 동의 확인",
                        ),
                    }
                return {
                    "stage": "DECIDE",
                    "nextAction": NextAction(
                        action="COMPLETE",
                        ruleReason="DONE",
                        targetFieldKeys=[],
                        reason=WORK_OWNER_CHECK_REASON,
                    ),
                }
            # 점검 제안은 한 상담에서 한 번은 한도와 상관없이 해 본다.
            suggested = any(
                m.sender == "AI" and is_inspection_suggestion(m.content) for m in req.messages
            )
            first_suggestion = (
                state.get("workCategoryFollowup") == "SUGGEST_INSPECTION" and not suggested
            )
            if (
                req.askCounts.get("work_category", -1) >= rules.followupLimit
                and not first_suggestion
            ):
                return {
                    "stage": "DECIDE",
                    "nextAction": NextAction(
                        action="ESCALATE_TO_OWNER",
                        ruleReason="LOW_CONFIDENCE",
                        targetFieldKeys=[],
                        reason=WORK_UNRESOLVED_REASON,
                    ),
                }
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ASK_MORE_INFO",
                    ruleReason="MISSING_FIELD",
                    targetFieldKeys=["work_category"],
                    reason="작업 유형을 대화로 확인할 필요가 있음",
                ),
            }
        if not req.business.autoBookingEnabled:
            return {
                "stage": "DECIDE",
                "nextAction": NextAction(
                    action="ESCALATE_TO_OWNER",
                    ruleReason="DONE",
                    targetFieldKeys=[],
                    reason=AUTO_BOOKING_OFF_REASON,
                ),
            }
        return {
            "stage": "DECIDE",
            "nextAction": NextAction(
                action="CHECK_SCHEDULE",
                ruleReason="DONE",
                targetFieldKeys=[],
                reason="현재 AI 수집 단계가 끝남. 지역·인증·일정은 Spring이 최종 검사",
            ),
        }

    def needs_manual(state: IntakeState) -> str:
        # 해당 자료의 검색/해석은 부가질문에만 제공한다. 예약 필수 항목에 추가하지 않는다.
        if (
            state.get("nextAction")
            and state["nextAction"].action == "ANSWER_SIDE_QUESTION"
            and state["nextAction"].reason not in {COST_QUESTION_REASON, UNSUPPORTED_SERVICE_REASON}
        ):
            return "search_manual"
        return "generate_reply"

    def search_manual(state: IntakeState) -> dict:
        fields = effective_fields(state)
        manufacturer = fields.get("manufacturer")
        model = fields.get("model")
        if not manufacturer or not model:
            return {"stage": "DECIDE", "manualHits": []}
        latest = next(
            (m.content for m in reversed(state["request"].messages) if m.sender == "CUSTOMER"), ""
        )
        hits = manual_search(latest, manufacturer, model)
        # 다른 제조사/모델의 매뉴얼을 섞지 않는다.
        valid = [hit for hit in hits if hit.manufacturer == manufacturer and hit.model == model]
        return {"stage": "DECIDE", "manualHits": valid}

    def cost_continuation(state: IntakeState) -> str:
        # 문의 상태는 입력 계약에 없으므로 직전 안내를 유지한다. 상태 변경은 Spring에 맡긴다.
        for message in reversed(state["request"].messages):
            if message.sender == "CUSTOMER":
                continue
            if message.sender == "OWNER":
                return ""
            previous = strip_cost_reply(message.content).strip()
            # 종료 안내를 먼저 판별해 이관 뒤의 비용 질문에 접수 문단만 반복하지 않는다.
            owner_reply = previous.removesuffix(f"\n\n{OWNER_INTAKE_GUIDANCE}")
            if owner_reply.rsplit("\n\n", 1)[-1].strip() in {
                OWNER_CHECK_REPLY,
                WORK_ESCALATION_REPLY,
                NON_REPAIR_WORK_REPLY,
                AUTO_BOOKING_OFF_REPLY,
                UNCLEAR_ESCALATION_REPLY,
                "지금은 증상을 확인하기 어려워 사장님 확인이 필요해요. "
                "남겨주신 내용을 바탕으로 상담을 이어가 주세요.",
            }:
                return ""
            if is_heating_question(previous):
                return HEATING_QUESTION
            previous = previous.rsplit("\n\n", 1)[-1].strip()
            if not previous:
                continue
            if previous == UNSUPPORTED_SERVICE_REPLY:
                break
            if previous.endswith(_SCHEDULE_REPLIES):
                return SCHEDULE_REPEAT_REPLY
            if not previous.startswith("안녕하세요"):
                return previous
            break
        if any(
            key not in effective_fields(state)
            for key in rules.required_fields(state["workCategory"].value)
        ):
            return "현재 어떤 불편이 있으신가요?"
        if state["workCategory"].status != "CONFIRMED":
            return (
                REPAIR_QUESTION
                if state["request"].business.activeWorkCategories == ["REPAIR"]
                else WORK_CATEGORY_QUESTION
            )
        return ""

    def heating_question_reply(state: IntakeState, content: str) -> str:
        if not is_heating_question(content):
            return content
        # 정상 대화의 사진 안내는 프론트가 맡고, 무관한 답변 뒤의 누락만 보완한다.
        after_off_topic = state["nextAction"].reason == OFF_TOPIC_REASON or any(
            message.sender == "AI" and strip_cost_reply(message.content).startswith(OFF_TOPIC_REPLY)
            for message in state["request"].messages
        )
        question = content.strip().removesuffix(HEATING_PHOTO_REQUEST).rstrip()
        return f"{question}\n{HEATING_PHOTO_REQUEST}" if after_off_topic else question

    def with_context_reply(state: IntakeState, content: str) -> str:
        if state["nextAction"].ruleReason == "SAFETY" or state.get("unsupportedService"):
            return content
        content = heating_question_reply(state, content)
        if not state["request"].business.autoBookingEnabled and state["nextAction"].action in {
            "COMPLETE",
            "ESCALATE_TO_OWNER",
        }:
            content = f"{content}\n\n{OWNER_INTAKE_GUIDANCE}"
        if state.get("mixedService"):
            content = f"{UNSUPPORTED_SERVICE_REPLY}\n\n{content}"
        if not state.get("costQuestion"):
            return content
        return f"{COST_REPLY}\n\n{content}" if content else COST_REPLY

    def generate_reply(state: IntakeState) -> dict:
        action = state["nextAction"]
        assert action is not None
        if action.action == "ANSWER_SIDE_QUESTION" and (help_reply := state.get("helpReply")):
            _, previous = latest_customer_and_previous_reply(state["request"].messages)
            last = previous.content if previous and previous.sender == "AI" else ""
            if help_reply == QUIT_REPLY:
                resume = ""
            elif last.endswith(_SCHEDULE_REPLIES):
                resume = SCHEDULE_PROCEED_REPLY
            elif is_repair_suggestion(last) or is_inspection_suggestion(last):
                resume = reask_question(previous)
            elif is_heating_question(last):
                resume = HEATING_QUESTION
            elif is_work_category_question(last) or asked_symptom_change(last):
                resume = last.rsplit("\n\n", 1)[-1]
            else:
                resume = "보일러를 쓰시면서 어떤 점이 불편하셨어요?"
            return {
                "stage": "SUMMARY",
                "reply": Reply(
                    content=heating_question_reply(
                        state, f"{help_reply}\n\n{resume}" if resume else help_reply
                    )
                ),
                "interpretations": [],
            }
        target = action.targetFieldKeys[0] if action.targetFieldKeys else None
        labels = {
            "manufacturer": "보일러 제조사",
            "model": "보일러 본체 모델명",
            "controller_model": "조절기 모델명",
            "boiler_type": "보일러 종류",
            "error_code": "오류코드",
            "symptom": "난방, 온수, 전원 중 어떤 부분이 작동하지 않는지",
        }
        if action.reason == UNSUPPORTED_SERVICE_REASON:
            content = UNSUPPORTED_SERVICE_REPLY
        elif action.reason == COST_QUESTION_REASON:
            content = cost_continuation(state)
        elif action.action == "ASK_MORE_INFO" and action.reason == OFF_TOPIC_REASON:
            _, previous = latest_customer_and_previous_reply(state["request"].messages)
            content = f"{OFF_TOPIC_REPLY}\n\n{redirect_question(previous)}"
        elif action.reason == GREETING_REASON:
            content = "안녕하세요! 보일러를 쓰시면서 어떤 점이 불편하셨어요?"
        elif action.reason == PHOTO_ONLY_REASON:
            _, previous = latest_customer_and_previous_reply(state["request"].messages)
            assert previous is not None
            content = previous.content.rsplit("\n\n", 1)[-1]
        elif action.action == "ASK_MORE_INFO" and action.reason == UNCLEAR_REASK_REASON:
            _, previous = latest_customer_and_previous_reply(state["request"].messages)
            if previous and is_repair_suggestion(previous.content):
                content = reask_question(previous)
            else:
                content = f"{UNCLEAR_REPLY_PREFIX} {reask_question(previous)}"
        elif action.action == "ASK_MORE_INFO":
            if target == "work_category":
                followup = state.get("workCategoryFollowup")
                # 최초 질문을 제외한 보완 횟수: 키 없음(-1) → 최초, 0 → 보완 1번째, 1 이상 → 2번째
                work_followups = state["request"].askCounts.get("work_category", -1)
                if action.reason == "수리 방문 동의 확인":
                    content = REPAIR_SUGGESTION
                elif followup == "SUGGEST_INSPECTION":
                    content = INSPECTION_SUGGESTION
                elif followup == "ASK_INSPECTION_REPAIR":
                    content = INSPECTION_REPAIR_QUESTION
                elif followup == "ASK_VISIT_PURPOSE":
                    content = VISIT_PURPOSE_QUESTION
                elif work_followups < 0:
                    latest, _ = latest_customer_and_previous_reply(state["request"].messages)
                    noise_target = pipe_noise_target(latest.content) if latest else None
                    if noise_target:
                        content = (
                            f"{noise_target}에서 이상한 소리가 나는군요. "
                            f"{PIPE_NOISE_WORK_QUESTION}\n"
                            f"{PIPE_NOISE_PHOTO_REQUEST.format(target=noise_target)}"
                        )
                    else:
                        content = (
                            REPAIR_QUESTION
                            if state["request"].business.activeWorkCategories == ["REPAIR"]
                            else WORK_CATEGORY_QUESTION
                        )
                else:
                    content = WORK_CATEGORY_RETRY_QUESTIONS[
                        min(work_followups, len(WORK_CATEGORY_RETRY_QUESTIONS) - 1)
                    ]
            elif target == "symptom":
                # 최초 질문을 제외한 횟수이므로 0부터 첫 보완 문구를 사용한다.
                followup_count = state["request"].askCounts.get("symptom", -1)
                latest, _ = latest_customer_and_previous_reply(state["request"].messages)
                change = next(
                    (c for c in state.get("conflicts", []) if c.fieldKey == "symptom"), None
                )
                before, after = (
                    (
                        symptom_summary(change.candidates[0].value),
                        symptom_summary(change.candidates[-1].value),
                    )
                    if change
                    else ("", "")
                )
                if change and before != after:
                    # 바뀐 증상을 'A → B'로 보여 주고 확인받는다.
                    content = symptom_change_question(before, after)
                elif followup_count < 0 and latest and heating_complaint(latest.content):
                    content = HEATING_QUESTION
                elif followup_count == 0:
                    content = (
                        "정확한 고장 원인은 몰라도 괜찮아요. 평소와 달라서 불편했던 점이 있었나요?"
                    )
                elif followup_count >= 1:
                    content = (
                        "처음 고장이라고 느끼셨을 때 어떤 상황이었나요? "
                        "기억나는 내용 한 가지만 말씀해주세요."
                    )
                else:
                    content = (
                        "어디에서 물이 새는지 등 누수 증상을 알려주실 수 있을까요?"
                        if state["workCategory"].value == "LEAK"
                        else (
                            "난방, 온수, 전원 중 어떤 부분이 작동하지 않는지 "
                            "알려주실 수 있을까요?\n"
                            "가능하시다면 보일러 본체(모델명 스티커)와 "
                            "조절기 사진도 함께 보내주세요."
                        )
                    )
            elif target:
                content = f"{labels.get(target, target)}을(를) 확인해 주실 수 있을까요?"
            else:
                content = "어떤 작업을 원하시는지 알려주실 수 있을까요?"
        elif action.action == "REQUEST_IMAGE":
            content = "확인 가능한 제품 라벨이나 오류 표시창 사진을 첨부해 주실 수 있을까요?"
        elif action.action == "CHECK_SCHEDULE":
            latest, previous = latest_customer_and_previous_reply(state["request"].messages)
            if previous is None or not previous.content.endswith(_SCHEDULE_REPLIES):
                content = SCHEDULE_READY_REPLY
            elif note := state.get("scheduleNote"):
                # 연락처와 함께 새 증상·오류코드를 말하면 반영했다는 말도 함께 한다.
                tail = (
                    SCHEDULE_UPDATED_REPLY
                    if latest is not None and _updated_by(state, latest)
                    else SCHEDULE_PROCEED_REPLY
                )
                content = f"{note}\n\n{tail}"
            elif latest is not None and _updated_by(state, latest):
                content = SCHEDULE_UPDATED_REPLY
            else:
                content = SCHEDULE_REPEAT_REPLY
        elif action.action == "COMPLETE":
            content = (
                NON_REPAIR_WORK_REPLY
                if action.reason == NON_REPAIR_WORK_REASON
                else WORK_ESCALATION_REPLY
            )
        elif action.action == "ESCALATE_TO_OWNER":
            if GAS_LEAK_REASON in state["safety"].reasons:
                content = (
                    "가스 누출이 의심돼요. 상담 답변이나 방문을 기다리지 말고, "
                    "안전한 곳에서 119 또는 가스 공급업체에 연락해 주세요."
                )
            elif action.ruleReason == "LOW_CONFIDENCE" and target == "symptom":
                content = (
                    "지금은 증상을 확인하기 어려워 사장님 확인이 필요해요. "
                    "남겨주신 내용을 바탕으로 상담을 이어가 주세요."
                )
            elif action.reason == UNCLEAR_ESCALATION_REASON:
                content = UNCLEAR_ESCALATION_REPLY
            elif action.reason in {WORK_UNRESOLVED_REASON, WORK_OWNER_CHECK_REASON}:
                content = WORK_ESCALATION_REPLY
            elif action.reason == AUTO_BOOKING_OFF_REASON:
                content = AUTO_BOOKING_OFF_REPLY
            else:
                content = OWNER_CHECK_REPLY
        elif action.action == "UNSERVICEABLE":
            content = "요청하신 작업은 현재 이 업체에서 제공하지 않아 접수를 진행하기 어렵습니다."
        elif action.action == "ANSWER_SIDE_QUESTION":
            hits = state.get("manualHits", [])
            if hits:
                content = (
                    "해당 제품의 매뉴얼에서 관련 내용을 확인했습니다. 참고 자료를 확인해 주세요."
                )
                interpretations = [
                    Interpretation(
                        kind="MANUAL",
                        text=hit.text,
                        reference={
                            "documentId": hit.documentId,
                            "page": str(hit.page) if hit.page is not None else "",
                        },
                    )
                    for hit in hits
                ]
                return {
                    "stage": "SUMMARY",
                    "reply": Reply(content=with_context_reply(state, content)),
                    "interpretations": interpretations,
                }
            guide = manual_guide_for(state)
            if guide is not None:
                return {
                    "stage": "SUMMARY",
                    "reply": Reply(content=guide.text),
                    "interpretations": [guide_interpretation(guide)],
                }
            if _manual_guide(state) is not None:
                # 설명서 근거는 있고 이미 안내했다. 같은 안내를 반복하지 않는다.
                return {
                    "stage": "SUMMARY",
                    "reply": Reply(content=GUIDE_ALREADY_SENT_REPLY),
                    "interpretations": [],
                }
            content = "확인 가능한 제품별 매뉴얼 근거가 없어 단정하여 안내하기 어렵습니다."
        else:
            content = "현재 문의 내용을 확인했습니다."
        req = state["request"]
        interpretations: list[Interpretation] = []
        if action.action == "ASK_MORE_INFO":
            latest, _ = latest_customer_and_previous_reply(req.messages)
            if latest and PHOTO_QUESTION.search(re.sub(r"\s+", "", latest.content)):
                content = f"{PHOTO_HELP}\n\n{content}"
        # 모델·오류코드(또는 증상)가 설명서 표에 있으면
        # 증상·조치를 먼저 알려 주고 다음 질문을 잇는다.
        guide = manual_guide_for(state)
        if guide is not None:
            content = f"{guide.text}\n\n{content}"
            interpretations.append(guide_interpretation(guide))
        # 판독 상태만 설명한다. targetFieldKeys에 없는 재촬영 요청을 덧붙이면
        # Spring의 항목별 askCounts에 잡히지 않는 보완 질문이 생긴다.
        if action.action in {"ASK_MORE_INFO", "CHECK_SCHEDULE", "COMPLETE"}:
            latest = next(
                (m.messageId for m in reversed(req.messages) if m.sender == "CUSTOMER"), None
            )
            latest_photos = {p.photoId for p in req.photos if p.messageId == latest}
            guidance = next(
                (g for g in reversed(state.get("photoGuidance", [])) if g.photoId in latest_photos),
                None,
            )
            if guidance:
                target_label = {
                    "LABEL": "보일러 본체의 제품 라벨",
                    "DISPLAY": "조절기 표시창",
                    "UNKNOWN": "제품 라벨이나 조절기 표시창",
                }[guidance.target]
                photo_status = {
                    "TARGET_NOT_VISIBLE": f"첨부한 사진에서 {target_label}을 확인하지 못했어요.",
                    "SMALL_TEXT": (
                        f"첨부한 사진은 글자가 작아 {target_label}의 일부 정보를 읽지 못했어요."
                    ),
                    "BLUR_LIKELY": (
                        f"첨부한 사진에서 {target_label}의 일부 글자를 선명하게 읽지 못했어요."
                    ),
                    "UNREADABLE": f"첨부한 사진에서 {target_label}의 일부 정보를 읽지 못했어요.",
                    "FILE_UNREADABLE": "첨부한 사진 파일을 읽지 못했어요.",
                    "ANALYSIS_FAILED": "사진을 분석하지 못했어요. 글로 계속 상담할 수 있어요.",
                }[guidance.reason]
                content = f"{photo_status}\n\n{content}"
            readings = [
                f"{labels[f.fieldKey]}: {f.value}"
                for f in state["facts"]
                if f.source == "PHOTO"
                and f.fieldKey != "symptom"
                and f.status == "CONFIRMED"
                and f.value
                and f.evidence.photoId in latest_photos
            ]
            if not readings and not guidance and latest_photos - set(req.processedPhotoIds):
                content = f"사진에서 읽은 정보가 없어요. 글로 계속 상담할 수 있어요.\n\n{content}"
            if readings:
                # 다음 작업 질문에 대한 동의와 판독 확인을 섞지 않는다.
                summary = "\n".join(readings)
                content = (
                    f"사진에서 이렇게 읽었어요.\n{summary}\n"
                    f"잘못 읽은 부분은 접수 화면에서 수정할 수 있어요.\n\n{content}"
                )
        return {
            "stage": "SUMMARY",
            "reply": Reply(content=with_context_reply(state, content)),
            "interpretations": interpretations,
        }

    def validate_result(state: IntakeState) -> dict:
        req = state["request"]
        valid_messages = {m.messageId for m in req.messages}
        valid_photos = {p.photoId for p in req.photos}
        # 기존 DB 필드에 연결된 사진/메시지 근거도 이 요청의 조회 범위 안에서만 유효하다.
        valid_photos.update(f.photoId for f in req.fields if f.photoId is not None)
        valid_messages.update(f.messageId for f in req.fields if f.messageId is not None)
        for fact in state["facts"]:
            if (
                fact.evidence.messageId is not None
                and fact.evidence.messageId not in valid_messages
            ):
                raise ValueError("다른 문의의 메시지 근거를 반환할 수 없습니다")
            if fact.evidence.photoId is not None and fact.evidence.photoId not in valid_photos:
                raise ValueError("다른 문의의 사진 근거를 반환할 수 없습니다")
        for conflict in state["conflicts"]:
            for candidate in conflict.candidates:
                if (
                    candidate.evidence
                    and candidate.evidence.messageId is not None
                    and candidate.evidence.messageId not in valid_messages
                ):
                    raise ValueError("다른 문의의 메시지 근거를 반환할 수 없습니다")
                if (
                    candidate.evidence
                    and candidate.evidence.photoId is not None
                    and candidate.evidence.photoId not in valid_photos
                ):
                    raise ValueError("다른 문의의 사진 근거를 반환할 수 없습니다")
        # 단순 참고 항목 미확인으로 사장님 알림·이관을 생성하면 안 된다.
        used_manual = any(item.kind == "MANUAL" for item in state["interpretations"])
        if used_manual and (manual_version is None or not manual_version.strip()):
            raise ValueError("매뉴얼을 사용한 응답에는 실제 매뉴얼 묶음 버전이 필요합니다")
        output = AnalyzeResult(
            requestId=req.requestId,
            inquiryId=req.inquiryId,
            inputVersion=req.inputVersion,
            ruleVersion=rules.version,
            manualVersion=manual_version if used_manual else None,
            promptVersion=PROMPT_VERSION,
            decidedBy="RULE",
            modelName=getattr(provider, "model", "mock"),
            usage=Usage(
                latencyMs=0,
                inputTokens=getattr(provider, "input_tokens", 0),
                outputTokens=getattr(provider, "output_tokens", 0),
            ),
            facts=state["facts"],
            conflicts=state["conflicts"],
            interpretations=state["interpretations"],
            workCategory=state["workCategory"],
            safety=state["safety"],
            intent=state["intent"],
            intentEvidence=state.get("intentEvidence"),
            analyzedPhotoIds=state.get("analyzedPhotoIds", []),
            photoGuidance=state.get("photoGuidance", []),
            nextAction=state["nextAction"],
            reply=state["reply"],
        )
        validate_schedule_handoff(req, output, rules)
        return {"stage": "SUMMARY", "result": output}

    def tracked(node, stage: AnalysisStage):
        if on_stage is None:
            return node
        if inspect.iscoroutinefunction(node):

            @wraps(node)
            async def async_node(state: IntakeState) -> dict:
                on_stage(stage)
                return await node(state)

            return async_node

        @wraps(node)
        def sync_node(state: IntakeState) -> dict:
            on_stage(stage)
            return node(state)

        return sync_node

    graph = StateGraph(IntakeState)

    # 1. 노드 등록
    for name, node, stage in (
        ("extract_message", aextract_inputs if asynchronous else extract_message, "EXTRACT"),
        ("merge_facts", merge_facts, "EXTRACT"),
        ("check_rules", check_rules, "DECIDE"),
        ("decide_action", decide_action, "DECIDE"),
        ("search_manual", search_manual, "DECIDE"),
        ("generate_reply", generate_reply, "SUMMARY"),
        ("validate_result", validate_result, "SUMMARY"),
    ):
        graph.add_node(name, tracked(node, stage))

    # 2. 시작
    graph.add_edge(START, "extract_message")

    # 3. 사진 유무에 따른 분기
    if asynchronous:
        graph.add_edge("extract_message", "merge_facts")
    else:
        graph.add_node("analyze_image", tracked(analyze_image, "EXTRACT"))
        graph.add_conditional_edges(
            "extract_message",
            needs_image,
            ["analyze_image", "merge_facts"],
        )
        graph.add_edge("analyze_image", "merge_facts")
    graph.add_edge("merge_facts", "check_rules")

    # 5. 강제 처리 여부에 따른 분기
    graph.add_conditional_edges(
        "check_rules",
        choose_route,
        ["generate_reply", "decide_action"],
    )

    # 6. 매뉴얼 검색 필요 여부에 따른 분기
    graph.add_conditional_edges(
        "decide_action",
        needs_manual,
        ["search_manual", "generate_reply"],
    )

    # 7. 답변 생성 및 검증
    graph.add_edge("search_manual", "generate_reply")
    graph.add_edge("generate_reply", "validate_result")
    graph.add_edge("validate_result", END)

    return graph.compile()
