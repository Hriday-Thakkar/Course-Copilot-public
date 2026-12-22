"""The PAT entry endpoints: write-only, never echo the token."""

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database import get_db
from app.main import app

TOKEN = "glpat-API-PLANTED-77aa"


@pytest.fixture
def client(db, enqueued, registry, tmp_path, monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("SECRET_KEY_FILE", str(tmp_path / "keys" / "secret.key"))
    get_settings.cache_clear()
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def test_status_before_any_token_is_not_configured(client):
    body = client.get("/api/credentials/gitlab-pat").json()
    assert body == {
        "credential_ref": "gitlab-pat",
        "configured": False,
        "updated_at": None,
    }


def test_enter_then_replace_the_token(client, db):
    from app.core.secret_store import SecretStore

    first = client.put("/api/credentials/gitlab-pat", json={"token": TOKEN})
    assert first.status_code == 200
    assert first.json()["configured"] is True
    assert first.json()["updated_at"] is not None
    assert SecretStore(db).get("gitlab-pat") == TOKEN

    second = client.put("/api/credentials/gitlab-pat", json={"token": "glpat-NEW"})
    assert second.status_code == 200
    assert SecretStore(db).get("gitlab-pat") == "glpat-NEW"


def test_no_response_ever_contains_the_token(client):
    responses = [
        client.put("/api/credentials/gitlab-pat", json={"token": TOKEN}),
        client.get("/api/credentials/gitlab-pat"),
        client.get("/api/resources"),
        client.delete("/api/credentials/gitlab-pat"),
    ]
    for response in responses:
        assert TOKEN not in response.text


def test_delete_removes_the_token(client):
    client.put("/api/credentials/gitlab-pat", json={"token": TOKEN})
    body = client.delete("/api/credentials/gitlab-pat").json()
    assert body["configured"] is False
    assert client.get("/api/credentials/gitlab-pat").json()["configured"] is False


def test_blank_token_is_refused_without_echoing_it(client):
    response = client.put("/api/credentials/gitlab-pat", json={"token": "   "})
    assert response.status_code == 422
    assert "empty" in response.json()["detail"]
    assert client.get("/api/credentials/gitlab-pat").json()["configured"] is False


def test_missing_token_field_is_a_422(client):
    assert client.put("/api/credentials/gitlab-pat", json={}).status_code == 422


@pytest.mark.parametrize("method", ["get", "put", "delete"])
def test_only_the_gitlab_pat_ref_exists(client, method):
    kwargs = {"json": {"token": TOKEN}} if method == "put" else {}
    response = getattr(client, method)("/api/credentials/anything-else", **kwargs)
    assert response.status_code == 404


def test_private_repo_flow_end_to_end(client, db, monkeypatch, tmp_path):
    """No token → clear error on the resource; after entering one, re-ingest
    gets past the credential step (git itself is faked)."""
    from app.core.ingestion import repo_fetch
    from app.core.ingestion.service import ingest_resource
    from tests.conftest import FakeLlm

    created = client.post(
        "/api/resources",
        json={
            "kind": "repo",
            "locator": "https://git.example.edu/team/private.git",
            "credential_ref": "gitlab-pat",
        },
    ).json()

    failed = ingest_resource(db, FakeLlm({}), created["id"])
    assert failed.ingest_status == "error"
    assert "No GitLab access token" in failed.ingest_error

    client.put("/api/credentials/gitlab-pat", json={"token": TOKEN})

    class Failed:
        returncode = 128
        stdout = ""
        stderr = "fatal: could not read from remote"

    monkeypatch.setattr(repo_fetch.subprocess, "run", lambda *a, **k: Failed())
    monkeypatch.setenv("REPO_CLONE_DIR", str(tmp_path / "clones"))
    get_settings.cache_clear()
    monkeypatch.setenv("SECRET_KEY_FILE", str(tmp_path / "keys" / "secret.key"))
    get_settings.cache_clear()

    retried = ingest_resource(db, FakeLlm({}), created["id"])
    # the credential step passed; the failure is now git's, not a missing token
    assert "No GitLab access token" not in (retried.ingest_error or "")
    assert "git failed" in retried.ingest_error
    assert TOKEN not in retried.ingest_error
