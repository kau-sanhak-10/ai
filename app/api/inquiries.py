"""DS-04 6장: Spring → FastAPI 내부 문의 분석 엔드포인트."""

import asyncio
import time
from functools import partial

from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError
from fastapi import APIRouter, Header, Request
from pydantic import ValidationError

from app.api.auth import authenticate_internal_key
from app.common.errors import BusinessException, ErrorCode
from app.common.response import AnalysisErrorResponse, ApiResponse
from app.core.config import get_settings
from app.intake.audit import record_analysis
from app.intake.bedrock_provider import BedrockExtractionProvider
from app.intake.context import PROMPT_VERSION
from app.intake.contracts import AnalyzeRequest, AnalyzeResult
from app.intake.diagnostics import AnalysisProgress
from app.intake.graph import build_workflow
from app.intake.photo_vision import analyze_photo, validate_s3_photo_url
from app.intake.providers import validate_photo_url
from app.intake.rules import load_rules

router = APIRouter(prefix="/internal/v1", tags=["internal-ai"])


async def _analyze(
    payload: AnalyzeRequest, *, progress: AnalysisProgress | None = None, photo_worker=None
) -> AnalyzeResult:
    settings = get_settings()
    if progress is None:
        progress = AnalysisProgress(manual_version=settings.manual_version)
    if payload.handlerMode != "AI":
        raise BusinessException(ErrorCode.INVALID_INPUT)
    started = time.perf_counter()
    provider = None
    rules = None
    status = "OK"
    error_type = None
    manual_version = settings.manual_version
    try:
        try:
            rules = load_rules()
            progress.rule_version = rules.version
        except RuntimeError as exc:
            raise BusinessException(ErrorCode.AI_RULES_UNAVAILABLE) from exc
        if not settings.bedrock_model_id or not settings.bedrock_model_id.strip():
            raise BusinessException(ErrorCode.AI_MODEL_ERROR)
        provider = BedrockExtractionProvider(
            settings.bedrock_model_id.strip(),
            timeout_seconds=settings.intake_timeout_seconds,
            photo_analyzer=partial(analyze_photo, settings=settings, worker=photo_worker)
            if settings.photo_s3_bucket
            else None,
        )
        progress.provider = provider
        graph = build_workflow(
            provider,
            rules,
            asynchronous=True,
            on_stage=progress.enter_stage,
            manual_version=settings.manual_version,
        )
        state = await graph.ainvoke({"request": payload, "observations": []})
        result: AnalyzeResult = state["result"]
        result.usage.latencyMs = int((time.perf_counter() - started) * 1000)
        manual_version = result.manualVersion
        return result
    except TimeoutError as exc:
        status, error_type = "AI_MODEL_TIMEOUT", type(exc).__name__
        raise BusinessException(ErrorCode.AI_MODEL_TIMEOUT) from exc
    except asyncio.CancelledError:
        # 외부 전체 제한이 취소한 분석도 finally에서 실패·사용량을 남긴다.
        status, error_type = "AI_MODEL_TIMEOUT", "CancelledError"
        raise
    except (ValueError, ValidationError, KeyError) as exc:
        status, error_type = "AI_OUTPUT_INVALID", type(exc).__name__
        raise BusinessException(ErrorCode.AI_OUTPUT_INVALID) from exc
    except BusinessException as exc:
        status, error_type = exc.error_code.code, type(exc).__name__
        raise
    except (ReadTimeoutError, ConnectTimeoutError) as exc:
        status, error_type = "AI_MODEL_TIMEOUT", type(exc).__name__
        raise BusinessException(ErrorCode.AI_MODEL_TIMEOUT) from exc
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        error = (
            ErrorCode.AI_MODEL_TIMEOUT
            if code == "ModelTimeoutException"
            else ErrorCode.AI_MODEL_ERROR
        )
        status, error_type = error.code, type(exc).__name__
        raise BusinessException(error) from exc
    except Exception as exc:
        # 외부 모델 SDK의 연결·권한·용량 문제는 내부 구현 정보를 노출하지 않는다.
        status, error_type = "AI_MODEL_ERROR", type(exc).__name__
        raise BusinessException(ErrorCode.AI_MODEL_ERROR) from exc
    finally:
        record_analysis(
            requestId=payload.requestId,
            inputVersion=payload.inputVersion,
            modelName=settings.bedrock_model_id,
            promptVersion=PROMPT_VERSION,
            ruleVersion=rules.version if rules else None,
            manualVersion=manual_version,
            failedStage=progress.stage if status != "OK" else None,
            latencyMs=int((time.perf_counter() - started) * 1000),
            inputTokens=getattr(provider, "input_tokens", 0),
            outputTokens=getattr(provider, "output_tokens", 0),
            modelCalls=getattr(provider, "model_calls", 0),
            usageReportedCalls=getattr(provider, "usage_reported_calls", 0),
            status=status,
            errorType=error_type,
        )


@router.post(
    "/inquiries/analyze",
    response_model=ApiResponse[AnalyzeResult],
    responses={status: {"model": AnalysisErrorResponse} for status in (400, 401, 502, 503, 504)},
)
async def analyze_inquiry(
    body: AnalyzeRequest,
    request: Request,
    x_internal_key: str | None = Header(default=None, alias="X-Internal-Key"),
) -> ApiResponse[AnalyzeResult]:
    # JSON 본문·사진 원본·비밀키는 로그에 남기지 않는다.
    settings = get_settings()
    progress = AnalysisProgress(manual_version=settings.manual_version)
    request.state.analysis_progress = progress
    authenticate_internal_key(x_internal_key)
    try:
        settings = get_settings()
        processed = set(body.processedPhotoIds)
        for photo in body.photos:
            validate_photo_url(photo.imageUrl)
            if settings.photo_s3_bucket and photo.photoId not in processed:
                validate_s3_photo_url(
                    photo.imageUrl, settings.photo_s3_bucket, settings.photo_s3_region
                )
    except ValueError as exc:
        raise BusinessException(ErrorCode.INVALID_INPUT) from exc
    try:
        async with asyncio.timeout(settings.intake_timeout_seconds):
            result = await _analyze(
                body, progress=progress, photo_worker=getattr(request.state, "photo_worker", None)
            )
    except TimeoutError as exc:
        raise BusinessException(ErrorCode.AI_MODEL_TIMEOUT) from exc
    return ApiResponse[AnalyzeResult].ok(result)
