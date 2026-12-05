"""AI-08: 실제 규칙 파일 조회와 읽기 전용 API 응답 계약."""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_serializer,
    field_validator,
    model_validator,
)

from app.common.errors import BusinessException, ErrorCode
from app.core.config import get_settings
from app.github_rules import GitHubHistoryUnavailable, GitHubRulesClient
from app.intake.rules import RULES_FILE, RULES_PATH, parse_rules

KST = timezone(timedelta(hours=9))


class RuleFile(BaseModel):
    path: str
    content: str


class CurrentRulesResult(BaseModel):
    version: str = Field(min_length=1)
    commitSha: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    deployedAt: AwareDatetime
    files: list[RuleFile] = Field(min_length=1)

    @field_validator("deployedAt", mode="before")
    @classmethod
    def require_iso_deployed_at(cls, value: object) -> datetime:
        # 숫자 문자열을 Unix 시각으로 자동 변환하지 않고 ISO 형식으로 먼저 읽는다.
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime):
            raise ValueError("배포 시각은 시간대를 포함한 ISO 8601 형식이어야 합니다")
        return value

    @field_serializer("deployedAt")
    def serialize_deployed_at(self, value: datetime) -> str:
        return value.astimezone(KST).isoformat()


class RuleHistoryEntry(BaseModel):
    commitSha: str = Field(min_length=1)
    message: str
    author: str
    committedAt: AwareDatetime
    deployed: bool
    isCurrent: bool

    @field_serializer("committedAt")
    def serialize_committed_at(self, value: datetime) -> str:
        return value.astimezone(KST).isoformat()

    @model_validator(mode="after")
    def require_current_deployment(self):
        if self.isCurrent and not self.deployed:
            raise ValueError("미배포 커밋을 현재 적용 버전으로 표시할 수 없습니다")
        return self


class RuleHistoryResult(BaseModel):
    content: list[RuleHistoryEntry]
    page: int = Field(ge=0)
    size: int = Field(ge=1, le=100)
    totalElements: int = Field(ge=0)
    totalPages: int = Field(ge=0)
    isLast: bool


class RuleHistoryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(default=0, ge=0)
    size: int = Field(default=20, ge=1, le=100)


def get_current_rules() -> CurrentRulesResult:
    settings = get_settings()
    try:
        # 검증한 내용과 반환할 내용을 일치시키기 위해 파일을 한 번만 읽는다.
        content = RULES_PATH.read_text(encoding="utf-8")
        rules = parse_rules(content)
        return CurrentRulesResult.model_validate(
            {
                "version": rules.version,
                "commitSha": settings.rules_commit_sha,
                "deployedAt": settings.rules_deployed_at,
                "files": [{"path": RULES_FILE, "content": content}],
            }
        )
    except (OSError, UnicodeError, RuntimeError, ValidationError) as exc:
        raise BusinessException(ErrorCode.RULES_UNAVAILABLE) from exc


async def get_rule_history(page: int, size: int) -> RuleHistoryResult:
    settings = get_settings()
    if settings.app_env not in {"dev", "prod"} or settings.rules_github_token is None:
        raise BusinessException(ErrorCode.RULES_UNAVAILABLE)
    current = get_current_rules()
    current_sha = current.commitSha.lower()
    branch = "main" if settings.app_env == "prod" else "develop"
    try:
        # 모든 페이지와 배포 상태 조회가 공유하는 예산이며 내부 재시도는 하지 않는다.
        async with asyncio.timeout(settings.rules_github_timeout_seconds):
            async with httpx.AsyncClient(
                base_url="https://api.github.com",
                headers={
                    "Authorization": f"Bearer {settings.rules_github_token.get_secret_value()}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2026-03-10",
                },
                timeout=settings.rules_github_timeout_seconds,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                github = GitHubRulesClient(client, settings.rules_github_repository)
                by_sha = {commit.sha: commit for commit in await github.commits(branch)}
                deployed = await github.deployed_commits(settings.app_env, current_sha)
                # YAML 변경이 없는 배포·복구도 보존하되 관계없는 일반 커밋은 포함하지 않는다.
                for sha in sorted(deployed - by_sha.keys()):
                    by_sha[sha] = await github.commit(sha)
                commits = sorted(
                    by_sha.values(),
                    key=lambda item: (item.commit.committer.date, item.sha),
                    reverse=True,
                )
                selected = commits[page * size : (page + 1) * size]
        total = len(commits)
        return RuleHistoryResult(
            content=[
                RuleHistoryEntry(
                    commitSha=commit.sha,
                    message=commit.commit.message,
                    author=commit.commit.author.name,
                    committedAt=commit.commit.committer.date,
                    deployed=commit.sha == current_sha or commit.sha in deployed,
                    isCurrent=commit.sha == current_sha,
                )
                for commit in selected
            ],
            page=page,
            size=size,
            totalElements=total,
            totalPages=(total + size - 1) // size,
            isLast=(page + 1) * size >= total,
        )
    except (httpx.HTTPError, TimeoutError, ValueError, GitHubHistoryUnavailable) as exc:
        raise BusinessException(ErrorCode.RULES_UNAVAILABLE) from exc
