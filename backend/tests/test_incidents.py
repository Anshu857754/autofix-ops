import logging

import pytest

VALID = {
    "title": "Database connection failed",
    "description": "Connection timeout in checkout service",
    "severity": "high",
}


def test_create_incident(developer_client):
    response = developer_client.post("/incidents", json=VALID)

    assert response.status_code == 201
    body = response.json()
    assert body["title"] == VALID["title"]
    assert body["status"] == "open"
    assert body["deleted_at"] is None


def test_list_incidents_pagination_filters_and_search(developer_client):
    first = developer_client.post("/incidents", json=VALID).json()
    second = developer_client.post(
        "/incidents",
        json={
            "title": "Checkout latency",
            "description": "Slow checkout response",
            "severity": "critical",
        },
    ).json()
    developer_client.patch(f"/incidents/{second['id']}", json={"status": "investigating"})

    page = developer_client.get("/incidents?limit=1&offset=0")
    assert page.status_code == 200
    assert page.json()["total"] == 2
    assert [item["id"] for item in page.json()["items"]] == [second["id"]]

    filtered = developer_client.get("/incidents?severity=critical&status=investigating&search=checkout")
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["id"] == second["id"]

    assert first["id"] != second["id"]


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=101",
        "offset=-1",
        "severity=urgent",
        "status=unknown",
        "search=",
        "search=%20%20",
    ]
)
def test_invalid_list_parameters_return_consistent_validation_error(developer_client, query):
    response = developer_client.get(f"/incidents?{query}")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_get_incident_by_id(developer_client):
    created = developer_client.post("/incidents", json=VALID).json()

    response = developer_client.get(f"/incidents/{created['id']}")

    assert response.status_code == 200
    assert response.json() == created


def test_update_incident_fields(developer_client):
    created = developer_client.post("/incidents", json=VALID).json()

    response = developer_client.patch(
        f"/incidents/{created['id']}",
        json={"title": "Updated database incident", "severity": "critical"},
    )

    assert response.status_code == 200
    assert response.json()["title"] == "Updated database incident"
    assert response.json()["severity"] == "critical"


def test_incident_lifecycle_and_reopen(developer_client):
    created = developer_client.post("/incidents", json=VALID).json()
    incident_id = created["id"]

    for next_status in ("investigating", "resolved", "closed"):
        response = developer_client.patch(
            f"/incidents/{incident_id}", json={"status": next_status}
        )
        assert response.status_code == 200
        assert response.json()["status"] == next_status

    reopened = developer_client.patch(
        f"/incidents/{incident_id}", json={"status": "investigating"}
    )
    assert reopened.status_code == 409
    assert reopened.json()["error"]["code"] == "invalid_status_transition"


def test_resolved_incident_can_be_reopened(developer_client):
    created = developer_client.post("/incidents", json=VALID).json()
    developer_client.patch(f"/incidents/{created['id']}", json={"status": "investigating"})
    developer_client.patch(f"/incidents/{created['id']}", json={"status": "resolved"})

    response = developer_client.patch(
        f"/incidents/{created['id']}", json={"status": "investigating"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "investigating"


def test_update_rejects_invalid_fields(developer_client):
    created = developer_client.post("/incidents", json=VALID).json()

    empty = developer_client.patch(f"/incidents/{created['id']}", json={})
    null_value = developer_client.patch(f"/incidents/{created['id']}", json={"title": None})
    invalid_severity = developer_client.patch(
        f"/incidents/{created['id']}", json={"severity": "urgent"}
    )

    assert empty.status_code == 422
    assert null_value.status_code == 422
    assert invalid_severity.status_code == 422


@pytest.mark.parametrize(
    "change",
    [
        {"severity": "urgent"},
        {"title": "ab"},
        {"description": "   "},
        {"unexpected": "field"},
    ],
)
def test_invalid_create_returns_validation_error(developer_client, change):
    response = developer_client.post("/incidents", json={**VALID, **change})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_missing_incident_operations_return_consistent_404(developer_client):
    missing_get = developer_client.get("/incidents/999")
    missing_update = developer_client.patch("/incidents/999", json={"title": "Valid title"})
    missing_delete = developer_client.delete("/incidents/999")

    for response in (missing_get, missing_update, missing_delete):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "incident_not_found"


def test_non_positive_incident_id_is_invalid(developer_client):
    response = developer_client.get("/incidents/0")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_delete_soft_deletes_and_hides_incident(developer_client):
    created = developer_client.post("/incidents", json=VALID).json()

    deleted = developer_client.delete(f"/incidents/{created['id']}")

    assert deleted.status_code == 204
    assert developer_client.get(f"/incidents/{created['id']}").status_code == 404
    page = developer_client.get("/incidents").json()
    assert page["total"] == 0


def test_create_incident_is_logged(developer_client, caplog):
    with caplog.at_level(logging.INFO, logger="app"):
        created = developer_client.post("/incidents", json=VALID).json()

    record = next(r for r in caplog.records if r.message == "incident_created")
    assert record.incident_id == created["id"]
