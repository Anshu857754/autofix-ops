import base64
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.github_client import GitHubAPIError, GitHubClient, GITHUB_API


def make_client(handler, monkeypatch):
    client = GitHubClient(
        app_id="12345",
        installation_id=67890,
        private_key="test-key",
        transport=httpx.MockTransport(handler),
    )
    monkeypatch.setattr(client, "_create_app_jwt", lambda: "test-app-jwt")
    return client


def token_response():
    return httpx.Response(
        201,
        json={
            "token": "test-installation-token",
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=45)).isoformat(),
        },
    )


def repository_response():
    return {
        "id": 123456789,
        "name": "autofix-ops",
        "full_name": "example/autofix-ops",
        "owner": {"login": "example"},
        "html_url": "https://github.com/example/autofix-ops",
        "description": "Operations service",
        "default_branch": "main",
        "visibility": "private",
        "private": True,
        "archived": False,
    }


def test_repository_scoped_installation_token_and_metadata(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/access_tokens"):
            assert request.headers["Authorization"] == "Bearer test-app-jwt"
            body = json.loads(request.content)
            assert body == {
                "repositories": ["example/autofix-ops"],
                "permissions": {"contents": "read"},
            }
            return token_response()
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer test-installation-token"
        assert request.headers["X-GitHub-Api-Version"] == "2026-03-10"
        return httpx.Response(200, json=repository_response())

    client = make_client(handler, monkeypatch)
    try:
        metadata = asyncio.run(client.get_repository("example", "autofix-ops"))
        repeated = asyncio.run(client.get_repository("example", "autofix-ops"))
        assert metadata["id"] == repeated["id"] == 123456789
        assert len(calls) == 3  # One token exchange, then two read requests.
        assert all(request.method in {"GET", "POST"} for request in calls)
    finally:
        asyncio.run(client.aclose())


def test_reads_branches_commits_and_utf8_source_without_write_calls(monkeypatch):
    methods = []
    source = "print('read only')\n"

    def handler(request):
        methods.append(request.method)
        if request.url.path.endswith("/access_tokens"):
            return token_response()
        if request.url.path.endswith("/branches"):
            return httpx.Response(
                200,
                json=[{"name": "main", "commit": {"sha": "abc123"}, "protected": True}],
            )
        if request.url.path.endswith("/commits"):
            return httpx.Response(
                200,
                json=[
                    {
                        "sha": "abc123",
                        "html_url": "https://github.com/example/autofix-ops/commit/abc123",
                        "commit": {
                            "message": "Initial commit",
                            "author": {"name": "Developer", "date": "2026-12-18T10:00:00Z"},
                        },
                    }
                ],
            )
        if request.url.path.endswith("/contents/README.md"):
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "path": "README.md",
                    "sha": "file-sha",
                    "size": len(source.encode("utf-8")),
                    "encoding": "base64",
                    "content": base64.b64encode(source.encode()).decode(),
                },
            )
        raise AssertionError("Unexpected GitHub API path")

    client = make_client(handler, monkeypatch)
    try:
        branches = asyncio.run(client.get_branches("example", "autofix-ops"))
        commits = asyncio.run(client.get_commits("example", "autofix-ops", "main"))
        file_data = asyncio.run(
            client.get_source_file("example", "autofix-ops", "README.md", "main")
        )
        assert branches[0]["commit"]["sha"] == "abc123"
        assert commits[0]["commit"]["message"] == "Initial commit"
        assert file_data["content"] == source
        assert set(methods) == {"GET", "POST"}
    finally:
        asyncio.run(client.aclose())


def test_rate_limit_is_reported_with_retry_after(monkeypatch):
    def handler(request):
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0", "Retry-After": "30"},
            json={"message": "private GitHub response"},
        )

    client = make_client(handler, monkeypatch)
    try:
        with pytest.raises(GitHubAPIError) as error:
            asyncio.run(client._send("GET", f"{GITHUB_API}/test", {}))
        assert error.value.status_code == 429
        assert error.value.code == "github_rate_limited"
        assert error.value.retry_after == "30"
        assert "private GitHub response" not in str(error.value)
    finally:
        asyncio.run(client.aclose())


def test_github_timeout_is_reported_without_details(monkeypatch):
    def handler(request):
        raise httpx.ReadTimeout("sensitive upstream request data", request=request)

    client = make_client(handler, monkeypatch)
    try:
        with pytest.raises(GitHubAPIError) as error:
            asyncio.run(client._send("GET", f"{GITHUB_API}/test", {}))
        assert error.value.status_code == 503
        assert error.value.code == "github_timeout"
        assert "sensitive upstream request data" not in str(error.value)
    finally:
        asyncio.run(client.aclose())


@pytest.mark.parametrize(
    ("status_code", "expected_status", "expected_code"),
    [
        (401, 502, "github_authentication_failed"),
        (403, 403, "github_permission_denied"),
        (404, 404, "github_resource_unavailable"),
        (422, 404, "github_resource_unavailable"),
        (503, 503, "github_unavailable"),
    ],
)
def test_github_failures_are_sanitized(
    monkeypatch, status_code, expected_status, expected_code
):
    def handler(request):
        return httpx.Response(status_code, json={"message": "sensitive upstream details"})

    client = make_client(handler, monkeypatch)
    try:
        with pytest.raises(GitHubAPIError) as error:
            asyncio.run(client._send("GET", f"{GITHUB_API}/test", {}))
        assert error.value.status_code == expected_status
        assert error.value.code == expected_code
        assert "sensitive upstream details" not in str(error.value)
    finally:
        asyncio.run(client.aclose())


def test_unconfigured_app_fails_without_network_call():
    client = GitHubClient.__new__(GitHubClient)
    client.app_id = None
    client.installation_id = None
    client.private_key = None
    with pytest.raises(GitHubAPIError) as error:
        client._ensure_configured()
    assert error.value.status_code == 503
    assert error.value.code == "github_not_configured"


def test_app_jwt_uses_rsa_signature_and_short_expiry():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    client = GitHubClient("app-123", 456, pem)
    try:
        app_jwt = client._create_app_jwt()
        claims = jwt.decode(
            app_jwt, private.public_key(), algorithms=["RS256"], options={"verify_exp": True}
        )
        assert claims["iss"] == "app-123"
        assert claims["exp"] - claims["iat"] <= 9 * 60
    finally:
        asyncio.run(client.aclose())
