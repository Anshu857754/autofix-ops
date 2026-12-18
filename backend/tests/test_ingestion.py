import asyncio
import hashlib
import hmac
import json
import uuid

from pydantic import SecretStr
from sqlalchemy import func, select

from app.config import settings
from app.github_client import GitHubAPIError
from app.main import app
from app.models import Incident, IncidentIngestion, WebhookDelivery
from app.repositories import get_github_client
from conftest import TestSession

WEBHOOK_SECRET = "test-webhook-secret-32-characters-minimum"
COMMIT_SHA = "a" * 40
FAKE_GITHUB_TOKEN = "ghp_" + "x" * 24
FAKE_AWS_ACCESS_KEY = "AKIA" + "A" * 16


class FakeIngestionGitHub:
    def __init__(self, logs=None):
        self.logs = logs if logs is not None else f"step failed\nGITHUB_TOKEN={FAKE_GITHUB_TOKEN}"
        self.calls = []

    async def get_repository(self, owner, name):
        self.calls.append(("repository", owner, name))
        return {
            "id": 7654321,
            "name": name,
            "full_name": f"{owner}/{name}",
            "owner": {"login": owner},
            "html_url": f"https://github.com/{owner}/{name}",
            "description": "fixture",
            "default_branch": "main",
            "visibility": "private",
            "private": True,
            "archived": False,
        }

    async def get_workflow_logs(self, owner, name, run_id):
        self.calls.append(("logs", owner, name, run_id))
        if isinstance(self.logs, Exception):
            raise self.logs
        return self.logs


async def fetch_ingestion(delivery_id):
    async with TestSession() as session:
        return await session.scalar(
            select(IncidentIngestion).join(WebhookDelivery).where(
                WebhookDelivery.delivery_id == delivery_id
            )
        )


async def count_rows(model):
    async with TestSession() as session:
        return await session.scalar(select(func.count()).select_from(model))


def make_workflow_payload(
    *, action="completed", conclusion="failure", run_id=445566, run_attempt=1
):
    return {
        "action": action,
        "repository": {
            "id": 7654321,
            "name": "autofix-ops",
            "full_name": "example/autofix-ops",
        },
        "workflow": {"id": 1234, "name": "CI", "path": ".github/workflows/ci.yml"},
        "workflow_run": {
            "id": run_id,
            "name": "CI",
            "workflow_id": 1234,
            "run_number": 88,
            "run_attempt": run_attempt,
            "status": "completed",
            "conclusion": conclusion,
            "head_sha": COMMIT_SHA,
            "head_branch": "main",
            "html_url": "https://github.com/example/autofix-ops/actions/runs/445566",
            "event": "push",
            "created_at": "2026-12-18T12:00:00Z",
            "updated_at": "2026-12-18T12:05:00Z",
            "run_started_at": "2026-12-18T12:01:00Z",
        },
    }


def signed_webhook(client, payload, *, delivery_id=None, event="workflow_run", secret=WEBHOOK_SECRET):
    delivery_id = delivery_id or str(uuid.uuid4())
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    response = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery_id,
            "X-Hub-Signature-256": f"sha256={signature}",
        },
    )
    return response, delivery_id, body, signature


def connect_test_repository(developer_client, fake):
    app.dependency_overrides[get_github_client] = lambda: fake
    response = developer_client.post(
        "/repositories", json={"owner": "example", "name": "autofix-ops"}
    )
    assert response.status_code == 201
    fake.calls.clear()
    return response.json()


def test_failed_workflow_creates_incident_and_stores_redacted_metadata(
    developer_client, monkeypatch
):
    monkeypatch.setattr(settings, "github_webhook_secret", SecretStr(WEBHOOK_SECRET))
    fake = FakeIngestionGitHub()
    repository = connect_test_repository(developer_client, fake)
    payload = make_workflow_payload()
    response, delivery_id, _, _ = signed_webhook(developer_client, payload)

    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "processed"
    assert result["incident_id"] is not None
    stored = asyncio.run(fetch_ingestion(delivery_id))
    assert stored is not None
    assert stored.incident_id == result["incident_id"]
    assert stored.connected_repository_id == repository["id"]
    assert stored.github_repo_id == 7654321
    assert stored.repository_full_name == "example/autofix-ops"
    assert stored.workflow_id == 1234
    assert stored.workflow_run_id == 445566
    assert stored.workflow_run_number == 88
    assert stored.commit_sha == COMMIT_SHA
    assert stored.failure_metadata["conclusion"] == "failure"
    assert FAKE_GITHUB_TOKEN not in stored.redacted_log_text
    assert "GITHUB_TOKEN=[REDACTED]" in stored.redacted_log_text
    assert f"GITHUB_TOKEN={FAKE_GITHUB_TOKEN}" not in response.text


def test_duplicate_delivery_id_does_not_create_a_second_incident(
    developer_client, monkeypatch
):
    monkeypatch.setattr(settings, "github_webhook_secret", SecretStr(WEBHOOK_SECRET))
    fake = FakeIngestionGitHub()
    connect_test_repository(developer_client, fake)
    delivery_id = str(uuid.uuid4())
    first, _, _, _ = signed_webhook(
        developer_client, make_workflow_payload(), delivery_id=delivery_id
    )
    second, _, _, _ = signed_webhook(
        developer_client, make_workflow_payload(), delivery_id=delivery_id
    )

    assert first.json()["status"] == "processed"
    assert second.json() == {"status": "duplicate", "incident_id": None}
    assert asyncio.run(count_rows(IncidentIngestion)) == 1
    assert fake.calls == [("logs", "example", "autofix-ops", 445566)]


def test_same_workflow_attempt_with_new_delivery_is_also_idempotent(
    developer_client, monkeypatch
):
    monkeypatch.setattr(settings, "github_webhook_secret", SecretStr(WEBHOOK_SECRET))
    fake = FakeIngestionGitHub()
    connect_test_repository(developer_client, fake)
    first, _, _, _ = signed_webhook(developer_client, make_workflow_payload())
    second, _, _, _ = signed_webhook(developer_client, make_workflow_payload())

    assert first.json()["status"] == "processed"
    assert second.json()["status"] == "duplicate"
    assert asyncio.run(count_rows(IncidentIngestion)) == 1
    assert asyncio.run(count_rows(WebhookDelivery)) == 2


def test_only_completed_failed_runs_are_ingested(developer_client, monkeypatch):
    monkeypatch.setattr(settings, "github_webhook_secret", SecretStr(WEBHOOK_SECRET))
    fake = FakeIngestionGitHub()
    connect_test_repository(developer_client, fake)

    success, _, _, _ = signed_webhook(
        developer_client, make_workflow_payload(conclusion="success")
    )
    in_progress, _, _, _ = signed_webhook(
        developer_client,
        make_workflow_payload(action="requested", conclusion=None, run_id=445567),
    )

    assert success.json()["status"] == "ignored"
    assert in_progress.json()["status"] == "ignored"
    assert asyncio.run(count_rows(IncidentIngestion)) == 0
    assert fake.calls == []


def test_unconnected_repository_is_recorded_but_does_not_create_incident(
    developer_client, monkeypatch
):
    monkeypatch.setattr(settings, "github_webhook_secret", SecretStr(WEBHOOK_SECRET))
    response, _, _, _ = signed_webhook(developer_client, make_workflow_payload())

    assert response.json()["status"] == "ignored"
    assert asyncio.run(count_rows(IncidentIngestion)) == 0
    assert asyncio.run(count_rows(WebhookDelivery)) == 1


def test_invalid_and_missing_signatures_are_rejected(developer_client, monkeypatch):
    monkeypatch.setattr(settings, "github_webhook_secret", SecretStr(WEBHOOK_SECRET))
    payload = json.dumps(make_workflow_payload()).encode()
    invalid = developer_client.post(
        "/webhooks/github",
        content=payload,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": str(uuid.uuid4()),
            "X-Hub-Signature-256": "sha256=" + "0" * 64,
        },
    )
    missing = developer_client.post(
        "/webhooks/github",
        content=payload,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": str(uuid.uuid4()),
        },
    )

    assert invalid.status_code == missing.status_code == 401
    assert invalid.json()["error"]["code"] == "invalid_webhook_signature"
    assert asyncio.run(count_rows(WebhookDelivery)) == 0


def test_malformed_payload_and_delivery_are_rejected(developer_client, monkeypatch):
    monkeypatch.setattr(settings, "github_webhook_secret", SecretStr(WEBHOOK_SECRET))
    body = b"{not-json"
    signature = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    malformed = developer_client.post(
        "/webhooks/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": str(uuid.uuid4()),
            "X-Hub-Signature-256": f"sha256={signature}",
        },
    )
    invalid_id, _, _, _ = signed_webhook(
        developer_client, make_workflow_payload(), delivery_id="not-a-uuid"
    )

    assert malformed.status_code == 400
    assert invalid_id.status_code == 400


def test_manual_log_ingestion_redacts_secrets_before_storage(developer_client):
    log = (
        "started\n"
        "password=hunter2\n"
        f"Authorization: Bearer {FAKE_GITHUB_TOKEN}\n"
        f"AWS key {FAKE_AWS_ACCESS_KEY}\n"
    )
    response = developer_client.post(
        "/incidents/logs?title=password%3Dhunter2%20manual%20logs&severity=high",
        content=log.encode(),
        headers={"Content-Type": "text/plain"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "processed"
    assert "hunter2" not in response.text
    async def find_manual_ingestion():
        async with TestSession() as session:
            return await session.scalar(
                select(IncidentIngestion).where(IncidentIngestion.source_type == "manual")
            )
    stored = asyncio.run(find_manual_ingestion())
    assert stored is not None
    async def find_incident():
        async with TestSession() as session:
            return await session.get(Incident, stored.incident_id)
    saved_incident = asyncio.run(find_incident())
    assert saved_incident is not None
    assert "hunter2" not in saved_incident.title
    assert "hunter2" not in stored.redacted_log_text
    assert FAKE_GITHUB_TOKEN not in stored.redacted_log_text
    assert FAKE_AWS_ACCESS_KEY not in stored.redacted_log_text
    assert stored.failure_metadata["secret_redactions_applied"] is True


def test_manual_log_ingestion_enforces_size_and_text_content_type(developer_client):
    too_large = developer_client.post(
        "/incidents/logs?title=Oversized%20diagnostic%20logs",
        content=b"a" * 1_000_001,
        headers={"Content-Type": "text/plain"},
    )
    wrong_type = developer_client.post(
        "/incidents/logs?title=Invalid%20content%20type",
        content=b"logs",
        headers={"Content-Type": "application/octet-stream"},
    )

    assert too_large.status_code == 413
    assert wrong_type.status_code == 415
    assert asyncio.run(count_rows(IncidentIngestion)) == 0


def test_manual_log_ingestion_requires_developer_or_admin(client, create_account):
    _, _, viewer_token = create_account("viewer", "logs-viewer@example.com")
    response = client.post(
        "/incidents/logs?title=Viewer%20log%20upload",
        content=b"not allowed",
        headers={
            "Authorization": f"Bearer {viewer_token}",
            "Content-Type": "text/plain",
        },
    )
    assert response.status_code == 403
