from typing import Literal

from pydantic import BaseModel, ConfigDict

AnalysisStage = Literal["EXTRACT", "DECIDE", "SUMMARY"]


class AnalysisFailure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    failedStage: AnalysisStage | None = None
    promptVersion: str | None = None
    ruleVersion: str | None = None
    manualVersion: str | None = None
    modelName: str | None = None


class ApiResponse[T](BaseModel):
    """백엔드 ApiResponse와 같은 형식: {success, code, message, result}."""

    success: bool
    code: str
    message: str
    result: T | None = None

    @classmethod
    def ok(cls, result: T | None = None) -> "ApiResponse[T]":
        return cls(success=True, code="OK", message="요청 성공", result=result)


class FieldErrorResponse(BaseModel):
    field: str
    reason: str


class AnalysisErrorResponse(ApiResponse[list[FieldErrorResponse]]):
    failure: AnalysisFailure
