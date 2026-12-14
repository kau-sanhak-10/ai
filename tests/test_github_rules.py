"""AI-08 / O-13: 외부 통신 없이 GitHub 커밋·배포 기록의 실제 HTTP 경로를 검증한다."""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app import rule_catalog
from app.core.config import get_settings
from app.intake.rules import RULES_FILE
from app.main import create_app

CURRENT = "a" * 40
LATEST = "b" * 40
PREVIOUS = "c" * 40
OTHER = "d" * 40
BASE = "/repos/kau-sanhak-10/ai"
CANONICAL_BASE = "/repositories/1404728704"
PATH = "/internal/v1/rules/history"
HEADERS = {"X-Internal-Key": "test-internal"}
REAL_ASYNC_CLIENT = httpx.AsyncClient


def commit(sha):
    day = {
        LATEST: "2026-12-01",
        CURRENT: "2026-11-30",
        PREVIOUS: "2026-11-29",
        OTHER: "2026-11-28",
    }.get(sha, "2026-11-01")
    return {
        "sha": sha,
        "commit": {
            "message": f"test commit {sha[:7]}",
            "author": {
                "name": "test-author",
                "email": "private@example.test",
                "date": f"{day}T01:00:00Z",
            },
            "committer": {"name": "test-committer", "date": f"{day}T02:00:00Z"},
        },
    }


class FakeGitHub:
    def __init__(self):
        self.commits = [commit(LATEST), commit(CURRENT), commit(PREVIOUS), commit(OTHER)]
        self.rule_shas = None
        self.extra_commits = {CURRENT: commit(CURRENT)}
        self.deployments = []
        self.statuses = {}
        self.requests = []
        self.override = None
        self.delay = 0
        self.canonical_links = True

    async def handle(self, request):
        self.requests.append(request)
        assert request.url.host == "api.github.com"
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer private-test-token"
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.override is not None:
            custom = self.override(request)
            if custom is not None:
                return custom
        path = request.url.path
        if path in {BASE + "/commits/develop", BASE + "/commits/main"}:
            return httpx.Response(200, json=self.commits[0] if self.commits else commit(CURRENT))
        if path == BASE + "/commits":
            assert request.url.params["path"] == RULES_FILE
            items = [
                item
                for item in self.commits
                if self.rule_shas is None or item["sha"] in self.rule_shas
            ]
        elif path.startswith(BASE + "/commits/"):
            sha = path.rsplit("/", 1)[-1]
            commits = {**self.extra_commits, **{item["sha"]: item for item in self.commits}}
            return httpx.Response(200, json=commits[sha]) if sha in commits else httpx.Response(404)
        elif path == BASE + "/deployments":
            items = self.deployments
        elif path.endswith("/statuses"):
            items = self.statuses[int(path.split("/")[-2])]
        else:
            raise AssertionError(f"예상하지 못한 GitHub 경로: {path}")
        page = int(request.url.params["page"])
        batch = items[(page - 1) * 100 : page * 100]
        headers = {}
        if page * 100 < len(items):
            next_url = request.url.copy_set_param("page", page + 1)
            if self.canonical_links:
                next_url = next_url.copy_with(path=CANONICAL_BASE + path[len(BASE) :])
            headers["Link"] = f'<{next_url}>; rel="next"'
        return httpx.Response(200, json=batch, headers=headers)


@pytest.fixture
def github(monkeypatch):
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("INTERNAL_KEY", "test-internal")
    monkeypatch.setenv("RULES_COMMIT_SHA", CURRENT)
    monkeypatch.setenv("RULES_DEPLOYED_AT", "2026-12-01T01:00:00Z")
    monkeypatch.setenv("RULES_GITHUB_TOKEN", "private-test-token")
    github = FakeGitHub()

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return REAL_ASYNC_CLIENT(transport=httpx.MockTransport(github.handle), **kwargs)

    monkeypatch.setattr(rule_catalog.httpx, "AsyncClient", client)
    return github


def get_history(**params):
    return TestClient(create_app()).get(PATH, params=params, headers=HEADERS)


def assert_unavailable(response):
    assert response.status_code == 503
    assert response.json()["code"] == "RULES_UNAVAILABLE"
    assert response.json()["result"] is None
    assert "failure" not in response.json()


def test_merges_environment_success_history_with_runtime_current_version(github):
    github.deployments = [
        {"id": 1, "sha": LATEST, "environment": "dev"},
        {"id": 2, "sha": PREVIOUS, "environment": "dev"},
        {"id": 3, "sha": OTHER, "environment": "prod"},
    ]
    github.statuses = {
        1: [{"state": "failure"}, {"state": "in_progress"}],
        2: [{"state": "inactive"}, {"state": "success"}],
        3: [{"state": "success"}],
    }
    response = get_history()
    assert response.status_code == 200
    result = response.json()["result"]
    flags = {item["commitSha"]: (item["deployed"], item["isCurrent"]) for item in result["content"]}
    assert flags == {
        LATEST: (False, False),
        CURRENT: (True, True),
        PREVIOUS: (True, False),
        OTHER: (False, False),
    }
    assert result["content"][0]["committedAt"] == "2026-12-01T11:00:00+09:00"
    assert "private@example.test" not in response.text
    assert not any(r.url.path.endswith("/3/statuses") for r in github.requests)
    deploy_query = next(
        r.url.params for r in github.requests if r.url.path == BASE + "/deployments"
    )
    assert deploy_query["environment"] == "dev"


@pytest.mark.parametrize(
    "state", ["error", "failure", "in_progress", "pending", "queued", "waiting", "future_state"]
)
def test_unsuccessful_deployment_is_not_marked_deployed(github, state):
    github.deployments = [{"id": 1, "sha": LATEST, "environment": "dev"}]
    github.statuses = {1: [{"state": state}]}
    result = get_history().json()["result"]
    assert result["content"][0]["deployed"] is False
    assert result["content"][1]["isCurrent"] is True


def test_retry_failure_does_not_erase_a_previous_success(github):
    github.deployments = [
        {"id": 2, "sha": PREVIOUS, "environment": "dev"},
        {"id": 1, "sha": PREVIOUS, "environment": "dev"},
    ]
    github.statuses = {2: [{"state": "failure"}], 1: [{"state": "success"}]}
    previous = get_history().json()["result"]["content"][2]
    assert previous["deployed"] is True and previous["isCurrent"] is False


def test_environment_waiting_status_does_not_break_history(github):
    # 실제 GitHub Environments 배포 상태 순서 (dev 배포마다 waiting이 끼어 있음, #29)
    github.deployments = [{"id": 1, "sha": PREVIOUS, "environment": "dev"}]
    github.statuses = {
        1: [
            {"state": "success"},
            {"state": "in_progress"},
            {"state": "queued"},
            {"state": "waiting"},
        ]
    }
    response = get_history()
    assert response.status_code == 200
    flags = {
        item["commitSha"]: (item["deployed"], item["isCurrent"])
        for item in response.json()["result"]["content"]
    }
    assert flags[PREVIOUS] == (True, False)
    assert flags[CURRENT] == (True, True)


def test_inactive_without_success_evidence_is_not_reported_as_undeployed(github):
    github.deployments = [{"id": 1, "sha": PREVIOUS, "environment": "dev"}]
    github.statuses = {1: [{"state": "inactive"}]}
    assert_unavailable(get_history())


@pytest.mark.parametrize("canonical_links", [False, True])
def test_success_on_second_status_page_is_found(github, canonical_links):
    github.canonical_links = canonical_links
    github.deployments = [{"id": 1, "sha": PREVIOUS, "environment": "dev"}]
    github.statuses = {1: [{"state": "pending"}] * 100 + [{"state": "success"}]}
    assert get_history().json()["result"]["content"][2]["deployed"] is True
    assert len([r for r in github.requests if r.url.path.endswith("/statuses")]) == 2


@pytest.mark.parametrize("canonical_links", [False, True])
def test_commit_pagination_is_complete_and_pinned_to_initial_head(
    github, monkeypatch, canonical_links
):
    github.canonical_links = canonical_links
    github.commits = [commit(LATEST)] + [commit(f"{n:040x}") for n in range(100)]
    monkeypatch.setenv("RULES_COMMIT_SHA", LATEST)
    get_settings.cache_clear()
    response = get_history(page=5, size=20)
    assert response.status_code == 200
    result = response.json()["result"]
    assert (result["totalElements"], result["totalPages"], result["isLast"]) == (101, 6, True)
    assert len(result["content"]) == 1
    requests = [r for r in github.requests if r.url.path == BASE + "/commits"]
    assert [r.url.params["page"] for r in requests] == ["1", "2"]
    assert all(r.url.params["sha"] == LATEST for r in requests)
    assert all(r.url.params["path"] == RULES_FILE for r in requests)


@pytest.mark.parametrize("canonical_links", [False, True])
def test_deployment_pagination_does_not_hide_an_older_success(github, canonical_links):
    github.canonical_links = canonical_links
    github.deployments = [{"id": n, "sha": OTHER, "environment": "prod"} for n in range(1, 101)] + [
        {"id": 101, "sha": PREVIOUS, "environment": "dev"}
    ]
    github.statuses = {101: [{"state": "success"}]}
    assert get_history().json()["result"]["content"][2]["deployed"] is True
    requests = [r for r in github.requests if r.url.path == BASE + "/deployments"]
    assert [r.url.params["page"] for r in requests] == ["1", "2"]


def test_out_of_range_page_is_not_a_query_failure(github):
    response = get_history(page=99)
    assert response.status_code == 200
    assert response.json()["result"]["content"] == []
    assert response.json()["result"]["totalElements"] == 4


def test_no_rule_changes_still_include_the_running_deployment(github):
    github.rule_shas = set()
    result = get_history().json()["result"]
    assert [item["commitSha"] for item in result["content"]] == [CURRENT]
    assert result["content"][0]["isCurrent"] is True
    assert result["totalElements"] == result["totalPages"] == 1


def test_only_rule_changes_and_actual_deployments_are_returned(github):
    github.rule_shas = {LATEST}
    github.deployments = [
        {"id": 1, "sha": PREVIOUS, "environment": "dev"},
        {"id": 2, "sha": OTHER, "environment": "dev"},
    ]
    github.statuses = {1: [{"state": "success"}], 2: [{"state": "failure"}]}
    result = get_history(size=2).json()["result"]
    assert [item["commitSha"] for item in result["content"]] == [LATEST, CURRENT]
    assert result["content"][0]["deployed"] is False
    assert result["content"][1]["isCurrent"] is True
    assert (result["totalElements"], result["totalPages"], result["isLast"]) == (3, 2, False)
    last = get_history(page=1, size=2).json()["result"]
    assert [item["commitSha"] for item in last["content"]] == [PREVIOUS]
    assert last["content"][0]["deployed"] is True
    assert last["content"][0]["isCurrent"] is False
    assert last["isLast"] is True


def test_rollback_commit_outside_the_branch_is_preserved(github, monkeypatch):
    rollback = "e" * 40
    github.extra_commits[rollback] = commit(rollback)
    github.rule_shas = {LATEST}
    monkeypatch.setenv("RULES_COMMIT_SHA", rollback)
    get_settings.cache_clear()
    result = get_history().json()["result"]
    assert {item["commitSha"] for item in result["content"]} == {LATEST, rollback}
    restored = next(item for item in result["content"] if item["isCurrent"])
    assert restored["commitSha"] == rollback and restored["deployed"] is True


def test_successful_deployment_outside_the_branch_is_preserved(github):
    deployed = "e" * 40
    github.extra_commits[deployed] = commit(deployed)
    github.rule_shas = {LATEST}
    github.deployments = [{"id": 1, "sha": deployed, "environment": "dev"}]
    github.statuses = {1: [{"state": "success"}]}
    result = get_history().json()["result"]
    assert {item["commitSha"] for item in result["content"]} == {LATEST, CURRENT, deployed}
    entry = next(item for item in result["content"] if item["commitSha"] == deployed)
    assert entry["deployed"] is True and entry["isCurrent"] is False


def test_same_commit_in_rules_and_deployments_is_not_duplicated(github):
    github.rule_shas = {CURRENT, PREVIOUS}
    github.deployments = [{"id": 1, "sha": PREVIOUS, "environment": "dev"}]
    github.statuses = {1: [{"state": "success"}]}
    result = get_history().json()["result"]
    assert [item["commitSha"] for item in result["content"]] == [CURRENT, PREVIOUS]
    assert result["totalElements"] == 2


def test_inactive_attempt_does_not_hide_success_of_another_deployment(github):
    github.deployments = [
        {"id": 2, "sha": PREVIOUS, "environment": "dev"},
        {"id": 1, "sha": PREVIOUS, "environment": "dev"},
    ]
    github.statuses = {2: [{"state": "inactive"}], 1: [{"state": "success"}]}
    assert get_history().json()["result"]["content"][2]["deployed"] is True


@pytest.mark.parametrize("sha", [CURRENT, PREVIOUS])
def test_missing_deployment_commit_metadata_is_a_query_failure(github, sha):
    github.rule_shas = {LATEST}
    github.deployments = [{"id": 1, "sha": PREVIOUS, "environment": "dev"}]
    github.statuses = {1: [{"state": "success"}]}
    github.override = lambda r: (
        httpx.Response(404) if r.url.path == BASE + f"/commits/{sha}" else None
    )
    assert_unavailable(get_history())


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503])
def test_github_errors_are_503_without_retry_or_secret_leak(github, caplog, status):
    github.override = lambda _: httpx.Response(status, json={"message": "private-github-error"})
    response = get_history()
    assert_unavailable(response)
    assert len(github.requests) == 1
    assert "private-github-error" not in response.text + caplog.text
    assert "private-test-token" not in response.text + caplog.text


@pytest.mark.parametrize("kind", ["json", "shape", "commit", "network", "redirect", "link"])
def test_malformed_or_unsafe_sources_never_become_empty_success(github, kind):
    def override(request):
        if kind == "json":
            return httpx.Response(200, content="not JSON")
        if kind == "shape" and request.url.path == BASE + "/commits":
            return httpx.Response(200, json={"message": "not a list"})
        if kind == "commit":
            return httpx.Response(200, json={"sha": "invalid"})
        if kind == "network":
            raise httpx.ConnectError("private-network", request=request)
        if kind == "redirect":
            return httpx.Response(302, headers={"Location": "https://other.example/private"})
        if kind == "link" and request.url.path == BASE + "/commits":
            return httpx.Response(
                200,
                json=github.commits,
                headers={"Link": '<https://other.example/private?page=2>; rel="next"'},
            )
        return None

    github.override = override
    assert_unavailable(get_history())
    assert all(r.url.host == "api.github.com" for r in github.requests)


@pytest.mark.parametrize(
    "next_link",
    [
        "https://api.github.com:invalid/repos/kau-sanhak-10/ai/commits?page=2",
        "https://api.github.com/repositories/not-an-id/commits?page=2",
        "https://api.github.com/repositories/1404728704/deployments?page=2",
        "https://api.github.com/repositories/1404728704/commits/extra?page=2",
        "https://api.github.com/repositories/1404728704/commits?page=3",
        "https://other.example/repositories/1404728704/commits?page=2",
        "http://api.github.com/repositories/1404728704/commits?page=2",
    ],
)
def test_invalid_pagination_link_returns_503_without_following_it(github, next_link, caplog):
    github.override = lambda r: (
        httpx.Response(200, json=github.commits, headers={"Link": f'<{next_link}>; rel="next"'})
        if r.url.path == BASE + "/commits"
        else None
    )
    response = get_history()
    assert_unavailable(response)
    assert [r.url.path for r in github.requests] == [BASE + "/commits/develop", BASE + "/commits"]
    assert "private-test-token" not in response.text + caplog.text


@pytest.mark.parametrize("deployed_at", ["20261130", "1796000400", "1796000400000"])
def test_invalid_deployment_timestamp_does_not_contact_github(github, monkeypatch, deployed_at):
    monkeypatch.setenv("RULES_DEPLOYED_AT", deployed_at)
    get_settings.cache_clear()
    assert_unavailable(get_history())
    assert github.requests == []


def test_timeout_is_shared_across_requests_and_never_returns_partial_history(github, monkeypatch):
    monkeypatch.setenv("RULES_GITHUB_TIMEOUT_SECONDS", "0.04")
    get_settings.cache_clear()
    github.delay = 0.025
    assert_unavailable(get_history())


@pytest.mark.parametrize("setting,value", [("RULES_GITHUB_TOKEN", ""), ("APP_ENV", "local")])
def test_missing_source_configuration_does_not_contact_github(github, monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    get_settings.cache_clear()
    assert_unavailable(get_history())
    assert github.requests == []


def test_unauthorized_request_cannot_trigger_github(github):
    response = TestClient(create_app()).get(PATH)
    assert response.status_code == 401
    assert github.requests == []


def test_prod_reads_main_and_prod_deployments(github, monkeypatch):
    monkeypatch.setenv("APP_ENV", "prod")
    get_settings.cache_clear()
    assert get_history().status_code == 200
    assert github.requests[0].url.path == BASE + "/commits/main"
    query = next(r.url.params for r in github.requests if r.url.path == BASE + "/deployments")
    assert query["environment"] == "prod"
