import asyncio
import json

import httpx
from pydantic import SecretStr
from sqlalchemy import select

from app.ai_client import OpenRouterClient, get_openrouter_client
from app.config import settings
from app.main import app
from app.models import IncidentIngestion, IncidentTriage, LLMUsage
from conftest import TestSession


TRIAGE_RESPONSE = {
    "category": "database_failure",
    "probable_severity": "high",
    "affected_components": ["PostgreSQL", "incident API"],
    "investigation_priority": "p1",
    "recommended_next_steps": [
        "Check database connectivity and recent PostgreSQL errors.",
        "Compare application errors with database availability metrics.",
    ],
    "evidence": [
        {"source": "description", "observation": "Incident creation returned HTTP 500."},
        {"source": "logs", "observation": "Database connection timed out."},
        {"source": "metadata", "observation": "Affected service is incident API."},
    ],
    "uncertainty_notes": ["The supplied logs do not establish the root cause."],
    "confidence": 0.82,
}


def create_mock_triage_client(developer_client, *, content=None, expected_logs=True):
    calls = []

    def handler(request):
        payload = json.loads(request.content)
        serialized_prompt = json.dumps(payload["messages"])
        assert "read-only incident triage agent" in serialized_prompt
        assert "do not execute commands" in serialized_prompt
        if expected_logs:
            assert "PostgreSQL connection timed out" in serialized_prompt
            assert "triage-test-secret" not in serialized_prompt
            assert "[REDACTED]" in serialized_prompt
        calls.append(payload)
        return httpx.Response(
            200,
            json={
                "id": "gen-triage-test",
                "model": "mock/triage-model",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(content or TRIAGE_RESPONSE),
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 400,
                    "completion_tokens": 120,
                    "total_tokens": 520,
                    "cost": 0.0025,
                },
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    config = settings.model_copy(
        update={
            "openrouter_api_key": SecretStr("test-only-openrouter-key"),
            "openrouter_model": "mock/triage-model",
            "openrouter_fallback_model": None,
            "openrouter_daily_budget_usd": 5.0,
            "openrouter_max_retries": 0,
        }
    )
    llm = OpenRouterClient(config, http_client=http, session_factory=TestSession)
    app.dependency_overrides[get_openrouter_client] = lambda: llm
    return llm, http, calls


def create_incident(developer_client):
    response = developer_client.post(
        "/incidents",
        json={
            "title": "Database connection failures",
            "description": "Incident creation returned HTTP 500 after database timeout.",
            "severity": "medium",
        },
    )
    assert response.status_code == 201
    return response.json()


def add_incident_logs(incident_id):
    async def store():
        async with TestSession() as db:
            db.add(
                IncidentIngestion(
                    incident_id=incident_id,
                    source_type="manual",
                    failure_metadata={"service": "incident API"},
                    redacted_log_text=(
                        "PostgreSQL connection timed out\n"
                        "OPENROUTER_API_KEY=triage-test-secret"
                    ),
                )
            )
            await db.commit()

    asyncio.run(store())


def get_triage_rows(incident_id):
    async def query():
        async with TestSession() as db:
            triage = await db.scalar(
                select(IncidentTriage).where(IncidentTriage.incident_id == incident_id)
            )
            usage = await db.scalar(
                select(LLMUsage).where(
                    LLMUsage.incident_id == incident_id,
                    LLMUsage.agent_name == "incident_triage",
                )
            )
            return triage, usage

    return asyncio.run(query())


def test_triage_initiation_uses_mocked_ai_and_persists_result_and_metadata(
    developer_client,
):
    incident = create_incident(developer_client)
    add_incident_logs(incident["id"])
    llm, http, calls = create_mock_triage_client(developer_client)
    try:
        response = developer_client.post(f"/incidents/{incident['id']}/triage")
    finally:
        asyncio.run(http.aclose())

    assert response.status_code == 201, response.text
    result = response.json()
    assert result["status"] == "succeeded"
    assert result["analysis"]["category"] == "database_failure"
    assert result["analysis"]["probable_severity"] == "high"
    assert result["analysis"]["investigation_priority"] == "p1"
    assert result["analysis"]["confidence"] == 0.82
    assert result["analysis"]["uncertainty_notes"]
    assert result["model_used"] == "mock/triage-model"
    assert result["generation_id"] == "gen-triage-test"
    assert result["prompt_tokens"] == 400
    assert result["completion_tokens"] == 120
    assert result["total_tokens"] == 520
    assert result["cost_usd"] == 0.0025
    assert result["duration_ms"] >= 0
    assert len(calls) == 1

    triage, usage = get_triage_rows(incident["id"])
    assert triage.analysis["category"] == "database_failure"
    assert triage.created_by_id is not None
    assert triage.input_characters > 0
    assert triage.completed_at is not None
    assert usage.status == "succeeded"
    assert usage.agent_name == "incident_triage"

    retrieved = developer_client.get(f"/incidents/{incident['id']}/triage")
    assert retrieved.status_code == 200
    assert retrieved.json()["id"] == result["id"]


def test_triage_rejects_invalid_ai_result_and_persists_failed_execution(developer_client):
    incident = create_incident(developer_client)
    invalid = {**TRIAGE_RESPONSE, "category": "run_shell_commands"}
    _, http, _ = create_mock_triage_client(
        developer_client, content=invalid, expected_logs=False
    )
    try:
        response = developer_client.post(f"/incidents/{incident['id']}/triage")
    finally:
        asyncio.run(http.aclose())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "invalid_structured_response"
    triage, usage = get_triage_rows(incident["id"])
    assert triage.status == "failed"
    assert triage.analysis is None
    assert triage.error_code == "invalid_structured_response"
    assert usage.status == "failed"


def test_only_developers_and_admins_can_initiate_triage(client, create_account):
    _, _, viewer_token = create_account("viewer", "triage-viewer@example.com")
    response = client.post(
        "/incidents/1/triage",
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert response.status_code == 403
