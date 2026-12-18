from app.github_client import GitHubAPIError
from app.main import app
from app.repositories import get_github_client


class FakeGitHubClient:
    def __init__(self):
        self.calls = []

    async def get_repository(self, owner, name):
        self.calls.append(("repository", owner, name))
        return {
            "id": 987654321,
            "name": name,
            "full_name": f"{owner}/{name}",
            "owner": {"login": owner},
            "html_url": f"https://github.com/{owner}/{name}",
            "description": "Read-only repository fixture",
            "default_branch": "main",
            "visibility": "private",
            "private": True,
            "archived": False,
        }

    async def get_branches(self, owner, name, per_page, page):
        self.calls.append(("branches", owner, name, per_page, page))
        return [{"name": "main", "commit": {"sha": "abc123"}, "protected": True}]

    async def get_commits(self, owner, name, branch, per_page, page):
        self.calls.append(("commits", owner, name, branch, per_page, page))
        return [
            {
                "sha": "abc123",
                "html_url": "https://github.com/example/autofix-ops/commit/abc123",
                "commit": {
                    "message": "Initial commit",
                    "author": {"name": "Developer", "date": "2026-12-18T10:00:00Z"},
                },
            }
        ]

    async def get_source_file(self, owner, name, path, ref):
        self.calls.append(("file", owner, name, path, ref))
        return {
            "path": path,
            "sha": "file-sha",
            "size": len(b"print('read only')"),
            "encoding": "utf-8",
            "content": "print('read only')",
        }


def install_fake(client, fake):
    app.dependency_overrides[get_github_client] = lambda: fake
    return client


def test_repository_connect_list_metadata_and_disconnect(developer_client):
    fake = FakeGitHubClient()
    client = install_fake(developer_client, fake)

    connected = client.post(
        "/repositories", json={"owner": "example", "name": "autofix-ops"}
    )
    assert connected.status_code == 201
    record = connected.json()
    assert record["full_name"] == "example/autofix-ops"
    assert record["github_repo_id"] == 987654321

    listed = client.get("/repositories?limit=1")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["id"] == record["id"]

    retrieved = client.get(f"/repositories/{record['id']}")
    assert retrieved.status_code == 200
    assert retrieved.json()["default_branch"] == "main"

    fake.calls.clear()
    disconnected = client.delete(f"/repositories/{record['id']}")
    assert disconnected.status_code == 204
    assert fake.calls == []  # Disconnect only removes the local link.
    assert client.get(f"/repositories/{record['id']}").status_code == 404
    assert client.get("/repositories").json()["total"] == 0


def test_branch_commit_and_source_file_apis_are_read_only(developer_client):
    fake = FakeGitHubClient()
    client = install_fake(developer_client, fake)
    connected = client.post(
        "/repositories", json={"owner": "example", "name": "autofix-ops"}
    ).json()
    repository_id = connected["id"]

    branches = client.get(f"/repositories/{repository_id}/branches?per_page=5")
    commits = client.get(f"/repositories/{repository_id}/commits?branch=main")
    source = client.get(
        f"/repositories/{repository_id}/contents?path=src%2Fmain.py&ref=main"
    )

    assert branches.status_code == 200
    assert branches.json()[0]["commit_sha"] == "abc123"
    assert commits.status_code == 200
    assert commits.json()[0]["message"] == "Initial commit"
    assert commits.json()[0]["committed_at"].startswith("2026-12-18T10:00:00")
    assert source.status_code == 200
    assert source.json()["content"] == "print('read only')"
    assert all(call[0] != "write" for call in fake.calls)


def test_repository_connection_requires_developer_or_admin(client, create_account):
    _, _, viewer_token = create_account("viewer", "repo-viewer@example.com")
    fake = FakeGitHubClient()
    install_fake(client, fake)

    response = client.post(
        "/repositories",
        json={"owner": "example", "name": "autofix-ops"},
        headers={"Authorization": f"Bearer {viewer_token}"},
    )

    assert response.status_code == 403
    assert fake.calls == []


def test_repository_access_is_owned_by_connecting_user(client, create_account):
    _, _, owner_token = create_account("developer", "repo-owner@example.com")
    _, _, other_token = create_account("developer", "repo-other@example.com")
    fake = FakeGitHubClient()
    install_fake(client, fake)
    connected = client.post(
        "/repositories",
        json={"owner": "example", "name": "autofix-ops"},
        headers={"Authorization": f"Bearer {owner_token}"},
    ).json()

    detail = client.get(
        f"/repositories/{connected['id']}",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    disconnect = client.delete(
        f"/repositories/{connected['id']}",
        headers={"Authorization": f"Bearer {other_token}"},
    )

    assert detail.status_code == disconnect.status_code == 404
    assert len(fake.calls) == 1


def test_admin_can_assign_repository_link_to_viewer(client, create_account):
    viewer, _, viewer_token = create_account("viewer", "repo-assigned@example.com")
    _, _, admin_token = create_account("admin", "repo-admin@example.com")
    fake = FakeGitHubClient()
    install_fake(client, fake)
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    connected = client.post(
        "/repositories",
        json={"owner": "example", "name": "autofix-ops"},
        headers=admin_headers,
    ).json()

    assignment = client.patch(
        f"/repositories/{connected['id']}/owner",
        json={"connected_by_id": viewer["id"]},
        headers=admin_headers,
    )
    read = client.get(
        f"/repositories/{connected['id']}",
        headers={"Authorization": f"Bearer {viewer_token}"},
    )

    assert assignment.status_code == 200
    assert assignment.json()["connected_by_id"] == viewer["id"]
    assert read.status_code == 200


def test_duplicate_connection_and_invalid_repository_name(developer_client):
    fake = FakeGitHubClient()
    client = install_fake(developer_client, fake)
    first = client.post(
        "/repositories", json={"owner": "example", "name": "autofix-ops"}
    )
    duplicate = client.post(
        "/repositories", json={"owner": "example", "name": "autofix-ops"}
    )
    invalid = client.post(
        "/repositories", json={"owner": "example", "name": "../private"}
    )

    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert invalid.status_code == 422


def test_file_path_traversal_is_rejected_before_github_request(developer_client):
    fake = FakeGitHubClient()
    client = install_fake(developer_client, fake)
    repository_id = client.post(
        "/repositories", json={"owner": "example", "name": "autofix-ops"}
    ).json()["id"]
    fake.calls.clear()

    response = client.get(
        f"/repositories/{repository_id}/contents?path=..%2Fsecrets.txt"
    )

    assert response.status_code == 422
    assert fake.calls == []


def test_github_errors_are_returned_without_upstream_details(developer_client):
    class RateLimitedClient(FakeGitHubClient):
        async def get_repository(self, owner, name):
            raise GitHubAPIError(
                429, "github_rate_limited", "GitHub rate limit reached", "42"
            )

    client = install_fake(developer_client, RateLimitedClient())
    response = client.post(
        "/repositories", json={"owner": "example", "name": "autofix-ops"}
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "42"
    assert response.json()["error"]["code"] == "github_rate_limited"
    assert "token" not in response.text.lower()
