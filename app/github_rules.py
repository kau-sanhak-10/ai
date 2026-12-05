"""GitHub의 커밋·Deployments를 읽기만 한다. 토큰·응답 원문을 기록하지 않는다."""

import re
from typing import Literal

import httpx
from pydantic import AwareDatetime, BaseModel, Field

from app.intake.rules import RULES_FILE


class GitHubHistoryUnavailable(Exception):
    pass


class CommitPerson(BaseModel):
    name: str
    date: AwareDatetime


class CommitDetail(BaseModel):
    message: str
    author: CommitPerson
    committer: CommitPerson


class GitHubCommit(BaseModel):
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    commit: CommitDetail


class GitHubDeployment(BaseModel):
    id: int = Field(gt=0, strict=True)
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    environment: str


class GitHubDeploymentStatus(BaseModel):
    state: Literal["error", "failure", "inactive", "in_progress", "queued", "pending", "success"]


class GitHubRulesClient:
    def __init__(self, client: httpx.AsyncClient, repository: str):
        self.client = client
        self.prefix = f"/repos/{repository}"

    async def _get(self, path: str, params: dict | None = None) -> httpx.Response:
        response = await self.client.get(self.prefix + path, params=params)
        if response.status_code != 200 or len(response.content) > 4 * 1024 * 1024:
            raise GitHubHistoryUnavailable()
        return response

    async def _pages(self, path: str, params: dict | None = None) -> list[dict]:
        items = []
        page = 1
        while True:
            response = await self._get(path, {**(params or {}), "per_page": 100, "page": page})
            batch = response.json()
            if not isinstance(batch, list) or any(not isinstance(item, dict) for item in batch):
                raise GitHubHistoryUnavailable()
            items.extend(batch)
            next_link = response.links.get("next")
            if next_link is None:
                return items
            # GitHub가 반환한 URL로 인증 토큰을 보내지 않고 고정 경로·다음 쪽만 사용한다.
            try:
                next_url = httpx.URL(next_link["url"])
            except httpx.InvalidURL as exc:
                raise GitHubHistoryUnavailable() from exc
            # GitHub는 저장소 이름 대신 숫자 ID를 쓰는 페이지 링크도 반환한다.
            valid_path = (
                next_url.path == self.prefix + path
                or re.fullmatch(r"/repositories/[1-9][0-9]*" + re.escape(path), next_url.path)
                is not None
            )
            if (
                not batch
                or next_url.scheme != "https"
                or next_url.host != "api.github.com"
                or not valid_path
                or next_url.params.get("page") != str(page + 1)
            ):
                raise GitHubHistoryUnavailable()
            page += 1

    async def commits(self, branch: str) -> list[GitHubCommit]:
        head = await self.commit(branch)
        # 페이지를 읽는 도중 브랜치가 움직여도 중복·누락이 없도록 시작 커밋을 고정한다.
        return [
            GitHubCommit.model_validate(item)
            for item in await self._pages("/commits", {"sha": head.sha, "path": RULES_FILE})
        ]

    async def commit(self, ref: str) -> GitHubCommit:
        result = GitHubCommit.model_validate((await self._get(f"/commits/{ref}")).json())
        if len(ref) == 40 and result.sha != ref.lower():
            raise GitHubHistoryUnavailable()
        return result

    async def deployed_commits(self, environment: str, current_sha: str) -> set[str]:
        # 현재 서버의 배포는 검증한 로컬 메타데이터를 기준으로 한다.
        deployed = {current_sha}
        unconfirmed = set()
        deployments = [
            GitHubDeployment.model_validate(item)
            for item in await self._pages("/deployments", {"environment": environment})
        ]
        for deployment in deployments:
            if deployment.environment != environment or deployment.sha in deployed:
                continue
            statuses = [
                GitHubDeploymentStatus.model_validate(item)
                for item in await self._pages(f"/deployments/{deployment.id}/statuses")
            ]
            states = {status.state for status in statuses}
            if "success" in states:
                deployed.add(deployment.sha)
            elif "inactive" in states:
                unconfirmed.add(deployment.sha)
        # 같은 커밋의 다른 배포에서도 성공을 확인하지 못하면 미배포라고 단정하지 않는다.
        if unconfirmed - deployed:
            raise GitHubHistoryUnavailable()
        return deployed
