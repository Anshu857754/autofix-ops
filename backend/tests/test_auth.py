from datetime import datetime, timedelta, timezone

import jwt

from app.config import settings
from app.security import JWT_ALGORITHM


def test_register_login_and_current_user(client, caplog):
    registered = client.post(
        "/auth/register",
        json={"email": "Viewer@Example.com", "password": "StrongPassword!2026"},
    )
    assert registered.status_code == 201
    user = registered.json()
    assert user["email"] == "viewer@example.com"
    assert user["role"] == "viewer"
    assert "hashed_password" not in user
    assert "password" not in user

    logged_in = client.post(
        "/auth/login",
        json={"email": "viewer@example.com", "password": "StrongPassword!2026"},
    )
    assert logged_in.status_code == 200
    token_data = logged_in.json()
    assert token_data["token_type"] == "bearer"
    assert token_data["expires_in"] == settings.access_token_expire_minutes * 60

    profile = client.get(
        "/auth/me", headers={"Authorization": f"Bearer {token_data['access_token']}"}
    )
    assert profile.status_code == 200
    assert profile.json()["id"] == user["id"]
    assert profile.json()["role"] == "viewer"
    assert "hashed_password" not in profile.json()
    assert "StrongPassword!2026" not in caplog.text
    assert token_data["access_token"] not in caplog.text


def test_registration_rejects_weak_password_and_role_escalation(client):
    weak = client.post(
        "/auth/register", json={"email": "weak@example.com", "password": "short"}
    )
    role_escalation = client.post(
        "/auth/register",
        json={
            "email": "admin@example.com",
            "password": "StrongPassword!2026",
            "role": "admin",
        },
    )

    assert weak.status_code == 422
    assert role_escalation.status_code == 422


def test_password_whitespace_is_preserved(client):
    password = "  StrongPassword!2026  "
    registered = client.post(
        "/auth/register",
        json={"email": "space@example.com", "password": password},
    )
    exact_password = client.post(
        "/auth/login", json={"email": "space@example.com", "password": password}
    )
    trimmed_password = client.post(
        "/auth/login",
        json={"email": "space@example.com", "password": password.strip()},
    )

    assert registered.status_code == 201
    assert exact_password.status_code == 200
    assert trimmed_password.status_code == 401


def test_duplicate_registration_is_case_insensitive(client):
    first = client.post(
        "/auth/register",
        json={"email": "same@example.com", "password": "StrongPassword!2026"},
    )
    duplicate = client.post(
        "/auth/register",
        json={"email": "SAME@example.com", "password": "StrongPassword!2026"},
    )

    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "account_unavailable"


def test_login_errors_do_not_disclose_account_existence(client):
    client.post(
        "/auth/register",
        json={"email": "known@example.com", "password": "StrongPassword!2026"},
    )
    wrong_password = client.post(
        "/auth/login", json={"email": "known@example.com", "password": "WrongPassword!2026"}
    )
    missing_account = client.post(
        "/auth/login", json={"email": "missing@example.com", "password": "WrongPassword!2026"}
    )

    assert wrong_password.status_code == missing_account.status_code == 401
    assert wrong_password.json() == missing_account.json()


def test_missing_malformed_and_expired_tokens_are_rejected(client, create_account):
    _, _, valid_token = create_account()
    missing = client.get("/auth/me")
    malformed = client.get("/auth/me", headers={"Authorization": "Bearer invalid"})
    expired_token = jwt.encode(
        {
            "sub": "1",
            "iat": datetime.now(timezone.utc) - timedelta(hours=2),
            "exp": datetime.now(timezone.utc) - timedelta(hours=1),
            "type": "access",
        },
        settings.jwt_secret_key.get_secret_value(),
        algorithm=JWT_ALGORITHM,
    )
    expired = client.get("/auth/me", headers={"Authorization": f"Bearer {expired_token}"})
    valid = client.get("/auth/me", headers={"Authorization": f"Bearer {valid_token}"})

    assert missing.status_code == malformed.status_code == expired.status_code == 401
    assert valid.status_code == 200


def test_incident_endpoints_require_authentication(client):
    responses = [
        client.get("/incidents"),
        client.post(
            "/incidents",
            json={"title": "Unauthorized incident", "description": "No bearer token"},
        ),
        client.get("/incidents/1"),
        client.patch("/incidents/1", json={"title": "Update unauthorized"}),
        client.delete("/incidents/1"),
    ]

    assert all(response.status_code == 401 for response in responses)


def test_viewer_can_read_only_owned_incidents(client, create_account):
    developer, _, developer_token = create_account("developer", "dev@example.com")
    viewer, _, viewer_token = create_account("viewer", "view@example.com")
    developer_headers = {"Authorization": f"Bearer {developer_token}"}
    viewer_headers = {"Authorization": f"Bearer {viewer_token}"}
    incident = client.post(
        "/incidents",
        json={"title": "Private developer incident", "description": "Owner only"},
        headers=developer_headers,
    ).json()

    own_list = client.get("/incidents", headers=developer_headers).json()
    viewer_list = client.get("/incidents", headers=viewer_headers).json()
    viewer_read_other = client.get(f"/incidents/{incident['id']}", headers=viewer_headers)
    viewer_create = client.post(
        "/incidents",
        json={"title": "Viewer cannot create", "description": "Read-only role"},
        headers=viewer_headers,
    )

    assert incident["owner_id"] == developer["id"]
    assert own_list["total"] == 1
    assert viewer["id"] != developer["id"]
    assert viewer_list["total"] == 0
    assert viewer_read_other.status_code == 404
    assert viewer_create.status_code == 403


def test_developer_cannot_read_or_change_another_owners_incident(
    client, create_account
):
    owner, _, owner_token = create_account("developer", "owner@example.com")
    other, _, other_token = create_account("developer", "other@example.com")
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}
    incident = client.post(
        "/incidents",
        json={"title": "Owned incident record", "description": "Private to owner"},
        headers=owner_headers,
    ).json()

    assert incident["owner_id"] == owner["id"]
    assert client.get(f"/incidents/{incident['id']}", headers=other_headers).status_code == 404
    assert client.patch(
        f"/incidents/{incident['id']}",
        json={"title": "Unauthorized update"},
        headers=other_headers,
    ).status_code == 404
    assert client.delete(
        f"/incidents/{incident['id']}", headers=other_headers
    ).status_code == 404
    assert other["id"] != owner["id"]


def test_admin_can_assign_incident_to_viewer(client, create_account):
    _, _, developer_token = create_account("developer", "assign-dev@example.com")
    viewer, _, viewer_token = create_account("viewer", "assigned-viewer@example.com")
    _, _, admin_token = create_account("admin", "assign-admin@example.com")
    incident = client.post(
        "/incidents",
        json={"title": "Assigned incident", "description": "Visible to its owner"},
        headers={"Authorization": f"Bearer {developer_token}"},
    ).json()

    assigned = client.patch(
        f"/incidents/{incident['id']}/owner",
        json={"owner_id": viewer["id"]},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    read_by_viewer = client.get(
        f"/incidents/{incident['id']}",
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    viewer_update = client.patch(
        f"/incidents/{incident['id']}",
        json={"title": "Viewer cannot edit"},
        headers={"Authorization": f"Bearer {viewer_token}"},
    )

    assert assigned.status_code == 200
    assert assigned.json()["owner_id"] == viewer["id"]
    assert read_by_viewer.status_code == 200
    assert viewer_update.status_code == 403


def test_admin_can_access_all_incidents_and_manage_roles(client, create_account):
    admin, _, admin_token = create_account("admin", "admin@example.com")
    _, _, developer_token = create_account("developer", "developer2@example.com")
    viewer, _, viewer_token = create_account("viewer", "promote@example.com")
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    developer_headers = {"Authorization": f"Bearer {developer_token}"}
    incident = client.post(
        "/incidents",
        json={"title": "Developer private incident", "description": "Admin access"},
        headers=developer_headers,
    ).json()

    fetched = client.get(f"/incidents/{incident['id']}", headers=admin_headers)
    all_incidents = client.get("/incidents", headers=admin_headers)
    role_update = client.patch(
        f"/auth/users/{viewer['id']}/role",
        json={"role": "developer"},
        headers=admin_headers,
    )
    promoted = client.post(
        "/incidents",
        json={"title": "Promoted developer incident", "description": "New role applied"},
        headers={"Authorization": f"Bearer {viewer_token}"},
    )

    assert fetched.status_code == 200
    assert all_incidents.json()["total"] == 1
    assert role_update.status_code == 200
    assert role_update.json()["role"] == "developer"
    assert promoted.status_code == 201


def test_only_admin_can_change_roles_and_cannot_demote_self(client, create_account):
    viewer, _, viewer_token = create_account("viewer", "role-viewer@example.com")
    admin, _, admin_token = create_account("admin", "self-admin@example.com")

    forbidden = client.patch(
        f"/auth/users/{viewer['id']}/role",
        json={"role": "admin"},
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    self_demotion = client.patch(
        f"/auth/users/{admin['id']}/role",
        json={"role": "viewer"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert forbidden.status_code == 403
    assert self_demotion.status_code == 409
