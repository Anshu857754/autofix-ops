# GitHub App setup

The repository integration authenticates as a GitHub App installation. Create an App and grant only:

- **Repository permissions: Contents: read-only and Actions: read-only**. GitHub's Metadata read permission is granted automatically. Contents is used for metadata and source reads; Actions is used to retrieve workflow logs for failed runs.
- Subscribe to the **Workflow run** webhook event if you are enabling automated incident ingestion. No repository write permissions are used.

Install the App on the GitHub account or organization and select the repositories the App may read. Copy the App ID and installation ID from the GitHub App settings. The API scopes each short-lived installation token to one requested repository and only the permission needed for that request (`contents: read` or, for workflow logs, `actions: read`).

## Local environment

Copy `.env.example` to `.env`, keep `.env` out of version control, and set:

- `GITHUB_APP_ID`
- `GITHUB_INSTALLATION_ID`
- `GITHUB_APP_PRIVATE_KEY`
- `GITHUB_WEBHOOK_SECRET` (a random value of at least 32 characters, shared with the GitHub App webhook configuration)

Set the private key to its PEM contents with newline characters represented as `\n` on one line, or supply the values as deployment secrets. Never commit the private key. The App private key is used only to sign short-lived App JWTs; installation tokens are held in process memory and are not stored in the database or logged.

Install the pinned dependencies and apply migrations from the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:PYTHONPATH = (Join-Path (Get-Location) 'backend')
.\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head
```

The module returns a configuration error until the three GitHub App settings are supplied. No GitHub connection is needed for the rest of the application to start.

## First administrator and authentication

After applying migrations, create the first administrator from the `backend` directory. The password is entered through hidden prompts and is never passed as a command-line argument:

```powershell
..\.venv\Scripts\python.exe -m app.create_admin
```

Use `POST /auth/login` with JSON email and password to obtain a bearer token. Include it as `Authorization: Bearer <access-token>` for repository APIs. Developers can connect and disconnect their own repositories. Viewers can list and read repositories assigned to them. Admins can access all connections and assign a connection to another active user.

## Repository endpoints

- `POST /repositories` with `{"owner":"org-or-user","name":"repo"}` to validate access and save a local connection.
- `GET /repositories` and `GET /repositories/{id}` for connected repository records and current GitHub metadata.
- `GET /repositories/{id}/branches?per_page=30&page=1` for branches.
- `GET /repositories/{id}/commits?branch=main&per_page=30&page=1` for commit history.
- `GET /repositories/{id}/contents?path=src/app.py&ref=main` for UTF-8 source files up to 1 MB.
- `PATCH /repositories/{id}/owner` (admin only) with `{"connected_by_id": 123}` to assign a local connection.
- `DELETE /repositories/{id}` to disconnect. This removes only the local connection; it does not change the GitHub repository or App installation.

The API never exposes installation tokens. The GitHub client performs repository reads and the installation-token exchange only. It does not create branches, commits, issues, pull requests, or change repository settings.

GitHub 404 responses are returned as a generic unavailable-repository error so private repository existence is not disclosed. Authentication failures, permission failures, rate limits (including `Retry-After`), timeouts, and service outages return sanitized API errors.

Tests mock GitHub HTTP responses and use PostgreSQL for repository persistence and access-control checks. A configured GitHub App is required for a live GitHub API smoke test.
