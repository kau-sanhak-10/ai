"""AI-08 / O-11·O-13: 실제 파일 조회와 미연결 이력의 거짓 성공 방지."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import rule_catalog
from app.api import rules as rules_api
from app.intake.rules import load_rules
from app.main import create_app
from app.rule_catalog import RuleHistoryEntry, RuleHistoryResult

KEY = "test-internal-key"
HEADERS = {"X-Internal-Key": KEY}
COMMIT = "a1b2c3d4" * 5
DEPLOYED_AT = "2026-11-30T01:00:00+00:00"
CURRENT = "/internal/v1/rules/current"
HISTORY = "/internal/v1/rules/history"


@pytest.fixture
def rules_file(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "inquiry_types.yaml"
    path.write_text(load_rules().model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(rule_catalog, "RULES_PATH", path)
    return path


@pytest.fixture
def rules_client(monkeypatch, rules_file) -> TestClient:
    monkeypatch.setenv("INTERNAL_KEY", KEY)
    monkeypatch.setenv("RULES_COMMIT_SHA", COMMIT)
    monkeypatch.setenv("RULES_DEPLOYED_AT", DEPLOYED_AT)
    return TestClient(create_app())


def assert_unavailable(response):
    assert response.status_code == 503
    assert response.json() == {
        "success": False,
        "code": "RULES_UNAVAILABLE",
        "message": "규칙을 조회할 수 없습니다",
        "result": None,
    }


def test_current_returns_validated_local_file_and_deployment(rules_client, rules_file):
    response = rules_client.get(CURRENT, headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "code": "OK",
        "message": "요청 성공",
        "result": {
            "version": load_rules(rules_file).version,
            "commitSha": COMMIT,
            "deployedAt": "2026-11-30T10:00:00+09:00",
            "files": [
                {
                    "path": "rules/inquiry_types.yaml",
                    "content": rules_file.read_text(encoding="utf-8"),
                }
            ],
        },
    }


@pytest.mark.parametrize(
    "deployed_at, expected",
    [
        ("2026-11-30T01:00:00Z", "2026-11-30T10:00:00+09:00"),
        ("2026-11-30T10:00:00+09:00", "2026-11-30T10:00:00+09:00"),
        ("2026-11-29T20:00:00-05:00", "2026-11-30T10:00:00+09:00"),
        ("2026-11-30T01:00:00.123456+00:00", "2026-11-30T10:00:00.123456+09:00"),
    ],
)
def test_current_accepts_timezone_bearing_iso_timestamp(
    monkeypatch, rules_file, deployed_at, expected
):
    monkeypatch.setenv("INTERNAL_KEY", KEY)
    monkeypatch.setenv("RULES_COMMIT_SHA", COMMIT)
    monkeypatch.setenv("RULES_DEPLOYED_AT", deployed_at)
    response = TestClient(create_app()).get(CURRENT, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["result"]["deployedAt"] == expected


@pytest.mark.parametrize("path", [CURRENT, HISTORY])
@pytest.mark.parametrize("key", [None, "wrong"])
def test_authentication_rejects_before_reading_sources(rules_client, monkeypatch, path, key):
    def unexpected_read(*args):
        pytest.fail("인증 실패 시 규칙·이력 소스를 읽으면 안 됩니다")

    monkeypatch.setattr(rules_api, "get_current_rules", unexpected_read)
    monkeypatch.setattr(rules_api, "get_rule_history", unexpected_read)
    headers = {} if key is None else {"X-Internal-Key": key}
    response = rules_client.get(path, headers=headers)
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"
    assert response.json()["result"] is None


@pytest.mark.parametrize("path", [CURRENT, HISTORY])
@pytest.mark.parametrize("configured_key", [None, ""])
def test_missing_server_key_never_authorizes(monkeypatch, path, configured_key):
    if configured_key is not None:
        monkeypatch.setenv("INTERNAL_KEY", configured_key)
    response = TestClient(create_app()).get(path, headers=HEADERS)
    assert response.status_code == 401


@pytest.mark.parametrize("path", [CURRENT, HISTORY])
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_rules_are_read_only(rules_client, rules_file, path, method):
    before = rules_file.read_bytes()
    response = rules_client.request(method, path, headers=HEADERS, json={"version": "new"})
    assert response.status_code == 405
    assert response.json()["code"] == "METHOD_NOT_ALLOWED"
    assert rules_file.read_bytes() == before


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RULES_COMMIT_SHA", None),
        ("RULES_COMMIT_SHA", ""),
        ("RULES_COMMIT_SHA", "not-a-commit"),
        ("RULES_DEPLOYED_AT", None),
        ("RULES_DEPLOYED_AT", ""),
        ("RULES_DEPLOYED_AT", "not-a-date"),
        ("RULES_DEPLOYED_AT", "2026-11-30T10:00:00"),
        ("RULES_DEPLOYED_AT", "20261130"),
        ("RULES_DEPLOYED_AT", "1796000400"),
        ("RULES_DEPLOYED_AT", "1796000400000"),
        ("RULES_DEPLOYED_AT", "1796000400.5"),
        ("RULES_DEPLOYED_AT", "-1"),
    ],
)
def test_invalid_metadata_does_not_invent_deployment(monkeypatch, rules_file, name, value):
    monkeypatch.setenv("INTERNAL_KEY", KEY)
    monkeypatch.setenv("RULES_COMMIT_SHA", COMMIT)
    monkeypatch.setenv("RULES_DEPLOYED_AT", DEPLOYED_AT)
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    client = TestClient(create_app())
    assert_unavailable(client.get(CURRENT, headers=HEADERS))
    assert client.get("/health").json() == {"status": "UP"}


@pytest.mark.parametrize("damage", ["missing", "json", "duplicate", "schema", "encoding"])
def test_bad_rule_file_never_returns_success(rules_client, rules_file, damage):
    content = rules_file.read_text(encoding="utf-8")
    if damage == "missing":
        rules_file.unlink()
    elif damage == "json":
        rules_file.write_text("{broken", encoding="utf-8")
    elif damage == "duplicate":
        rules_file.write_text('{"version":"shadowed",' + content[1:], encoding="utf-8")
    elif damage == "schema":
        data = json.loads(content)
        data["followupLimit"] = -1
        rules_file.write_text(json.dumps(data), encoding="utf-8")
    else:
        rules_file.write_bytes(b"\xff")
    assert_unavailable(rules_client.get(CURRENT, headers=HEADERS))


def test_current_only_exposes_fixed_rule_file(rules_client, rules_file):
    private_file = rules_file.parent / ".env"
    private_file.write_text("INTERNAL_KEY=must-not-leak", encoding="utf-8")
    response = rules_client.get(CURRENT, params={"path": str(private_file)}, headers=HEADERS)
    assert response.status_code == 200
    assert "must-not-leak" not in response.text
    assert [f["path"] for f in response.json()["result"]["files"]] == ["rules/inquiry_types.yaml"]


def test_unconnected_history_is_unavailable_not_empty(rules_client):
    assert_unavailable(rules_client.get(HISTORY, headers=HEADERS))


@pytest.mark.parametrize(
    "params",
    [
        {"page": -1},
        {"page": "invalid"},
        {"size": 0},
        {"size": 101},
        {"size": ""},
        {"unexpected": "value"},
    ],
)
def test_history_rejects_invalid_query(rules_client, params):
    response = rules_client.get(HISTORY, params=params, headers=HEADERS)
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_INPUT"
    assert response.json()["result"]


@pytest.mark.parametrize("params, page, size", [({}, 0, 20), ({"page": 2, "size": 100}, 2, 100)])
def test_history_contract_and_query_forwarding(rules_client, monkeypatch, params, page, size):
    # 이력 소스만 대체한다. 실제 GitHub·배포 연동 성공을 의미하지 않는다.
    async def history_source(actual_page, actual_size):
        assert (actual_page, actual_size) == (page, size)
        return RuleHistoryResult(
            content=[
                RuleHistoryEntry(
                    commitSha=COMMIT,
                    message="규칙 검증 사례",
                    author="test-author",
                    committedAt=DEPLOYED_AT,
                    deployed=True,
                    isCurrent=True,
                )
            ],
            page=actual_page,
            size=actual_size,
            totalElements=page * size + 1,
            totalPages=page + 1,
            isLast=True,
        )

    monkeypatch.setattr(rules_api, "get_rule_history", history_source)
    response = rules_client.get(HISTORY, params=params, headers=HEADERS)
    assert response.status_code == 200
    result = response.json()["result"]
    assert set(result) == {"content", "page", "size", "totalElements", "totalPages", "isLast"}
    assert result["content"][0]["committedAt"] == "2026-11-30T10:00:00+09:00"
    assert (result["page"], result["size"]) == (page, size)


def test_undeployed_commit_cannot_be_marked_current():
    with pytest.raises(ValidationError, match="미배포"):
        RuleHistoryEntry(
            commitSha=COMMIT,
            message="미배포 변경",
            author="test-author",
            committedAt=DEPLOYED_AT,
            deployed=False,
            isCurrent=True,
        )
