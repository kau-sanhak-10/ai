"""AI-08 / O-11·O-13: Spring 전용 읽기 전용 규칙 조회."""

from typing import Annotated

from fastapi import APIRouter, Header, Query

from app.api.auth import authenticate_internal_key
from app.common.response import ApiResponse
from app.rule_catalog import (
    CurrentRulesResult,
    RuleHistoryQuery,
    RuleHistoryResult,
    get_current_rules,
    get_rule_history,
)

router = APIRouter(prefix="/internal/v1/rules", tags=["internal-rules"])


@router.get("/current", response_model=ApiResponse[CurrentRulesResult])
def current_rules(
    x_internal_key: str | None = Header(default=None, alias="X-Internal-Key"),
) -> ApiResponse[CurrentRulesResult]:
    authenticate_internal_key(x_internal_key)
    return ApiResponse[CurrentRulesResult].ok(get_current_rules())


@router.get("/history", response_model=ApiResponse[RuleHistoryResult])
async def rule_history(
    query: Annotated[RuleHistoryQuery, Query()],
    x_internal_key: str | None = Header(default=None, alias="X-Internal-Key"),
) -> ApiResponse[RuleHistoryResult]:
    authenticate_internal_key(x_internal_key)
    return ApiResponse[RuleHistoryResult].ok(await get_rule_history(query.page, query.size))
