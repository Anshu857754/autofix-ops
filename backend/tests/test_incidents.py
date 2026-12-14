import logging

import pytest

VALID = {
    "title": "Database connection failed",
    "description": "Connection timeout in checkout service",
    "severity": "high",
}


def test_create_incident(client):
    response = client.post("/incidents", json=VALID)

    assert response.status_code == 201
    body = response.json()
    assert body["title"] == VALID["title"]
    assert body["status"] == "open"


def test_list_incidents_newest_first(client):
    client.post("/incidents", json=VALID)
    client.post("/incidents", json={**VALID, "title": "Second incident"})

    response = client.get("/incidents")

    assert response.status_code == 200
    titles = [item["title"] for item in response.json()]
    assert titles == ["Second incident", VALID["title"]]


def test_get_incident_by_id(client):
    created = client.post("/incidents", json=VALID).json()

    response = client.get(f"/incidents/{created['id']}")

    assert response.status_code == 200
    assert response.json() == created


def test_missing_incident_returns_404(client):
    response = client.get("/incidents/999")

    assert response.status_code == 404


@pytest.mark.parametrize(
    "change",
    [{"severity": "urgent"}, {"title": "ab"}, {"description": "   "}],
)
def test_invalid_input_returns_422(client, change):
    response = client.post("/incidents", json={**VALID, **change})

    assert response.status_code == 422


def test_create_incident_is_logged(client, caplog):
    with caplog.at_level(logging.INFO, logger="app"):
        created = client.post("/incidents", json=VALID).json()

    record = next(r for r in caplog.records if r.message == "incident_created")
    assert record.incident_id == created["id"]
