# Development Progress

## Initial project setup review

Reviewed the existing project setup on 2026-12-18. The initial setup is in place; the home, health, and about routes were already implemented, so their working code was preserved.

### Repository structure

- `backend/app/` contains the FastAPI application, settings, database, incident routes, schemas, models, and logging configuration.
- `backend/tests/` contains the existing incident tests and fixtures.
- `backend/alembic/` and `backend/alembic.ini` contain the existing database migration setup.
- The root contains `requirements.txt`, `docker-compose.yml`, `.env`, and the Windows virtual environment `.venv/`.
- The root `autofix-ops/` directory is present; it contains no tracked application files at this stage.

### Environment and dependencies

- The existing virtual environment uses CPython 3.14.7 and is located at `.venv/`.
- The pinned dependencies in `requirements.txt` are installed; `python -m pip check` reported no broken requirements.
- Application settings read `DATABASE_URL` from the root `.env` file, with environment variables available through Pydantic Settings. The actual local credential values are intentionally not copied into this document.
- `.env` is excluded from Git.

### Application and endpoints

- The ASGI entry point is `backend/app/main.py` (`app.main:app` with `backend` on `PYTHONPATH`).
- FastAPI metadata is configured with the project title, description, and version. The existing incident router and database health route remain registered.
- `GET /`, `GET /health`, and `GET /about` were already implemented and return their expected JSON responses.
- FastAPI's generated OpenAPI document and Swagger UI are enabled at `/openapi.json` and `/docs`.

### Ignore rules and changes

- Updated `.gitignore` to exclude pytest cache files and compiled Python files in addition to the existing virtual environments, `.env`, logs, and generated modernize runtime directory.
- Existing uncommitted changes in `backend/app/incidents.py` and `backend/app/schemas.py` were left untouched.
- No future-phase features were added.

### Verification

Ran from the repository root in Windows PowerShell:

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location) 'backend')
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -c "from fastapi.testclient import TestClient; from app.main import app; c=TestClient(app); paths=['/', '/health', '/about', '/openapi.json', '/docs']; [print(path, c.get(path).status_code, c.get(path).headers.get('content-type')) for path in paths]"
```

Results: dependency check passed; all five routes returned HTTP 200. The three application endpoints and OpenAPI returned JSON, and `/docs` returned HTML.

## PostgreSQL and incident API verification

Reviewed the compose service, SQLAlchemy async engine, Pydantic Settings configuration, incident model, and Alembic setup on 2026-12-18.

- Docker showed the existing `autofix-ops-db-1` container was stopped. Started the existing `db` service with `docker compose up -d db`; retained its configured named `pgdata` volume.
- Verified the configured application database URL authenticates successfully and executes `SELECT 1`. Credential values were not printed or added to this document.
- Alembic history contains revision `45984509b696` (`create incidents table`). `alembic current` reported that revision at `head`; `alembic upgrade head` completed successfully, with no pending migration.
- The database health endpoint returned `200` with `{"database":"connected"}`. The incident creation endpoint returned `201` and a persisted incident; the exact verification incident was then removed through the API.
- The reported HTTP 500 was not reproducible after PostgreSQL was started. The observed cause was the stopped database container; the app configuration, credentials, model, and applied migration worked once the database was available.
- The existing pytest fixture drops and recreates tables in `autofix_ops_test`. To avoid touching an existing test database, added the optional `AUTOFIX_TEST_DATABASE` override in `backend/tests/conftest.py`, created a fresh isolated validation database, and ran the full suite there: **8 passed**. The isolated database is left in place; no existing database was dropped or altered for the test run.

## Day 3: incident API

Completed the incident API work on 2026-12-18.

- Added list pagination (`limit`, `offset`) with total count, severity and status filters, and case-insensitive search across title and description. Deleted incidents are excluded from collection results.
- Added input constraints for pagination, filters, search, path IDs, request fields, and unknown payload fields. API errors now use a consistent `error` envelope, including request validation, missing incidents, invalid status changes, and unexpected server errors.
- Added explicit lifecycle transitions: `open -> investigating -> resolved -> closed`; a resolved incident can return to investigating. Unsupported transitions return HTTP 409.
- Changed DELETE to set `deleted_at` rather than remove the row. Deleted incidents are hidden from retrieve, update, and list operations while the database retains their record.
- Extended structured JSON logging to include safe operation context such as incident ID, result count, pagination offset, updated field names, and rejected status transitions.
- Added Alembic revision `a01d7f2c9b31` to add the nullable `incidents.deleted_at` column. Applied successfully; the PostgreSQL database reports this revision at `head`.
- Expanded automated coverage for all CRUD operations, pagination, filters, search, validation errors, missing incidents, lifecycle transitions, logging, and soft deletion.

### Day 3 verification

- Ran the full test suite against the isolated PostgreSQL test database (`AUTOFIX_TEST_DATABASE=autofix_ops_validation_20261218`): **22 passed**, no warnings.
- Exercised the full API sequence against the configured application PostgreSQL database: create **201**, filtered/search list **200**, retrieve **200**, update **200**, soft-delete **204**, then retrieve **404**. The verification incident remains as a soft-deleted history record.
- No known Day 3 implementation issues remain. The list response now has an envelope (`items`, `total`, `limit`, `offset`) to support pagination; existing clients that expected a bare JSON list need to read `items`.
- AI agent functionality remains out of scope and was not implemented.

## Authentication and authorization

Implemented on 2026-12-18.

- Added a `users` model with normalized unique email, Argon2 password hash, active flag, creation time, and `admin`, `developer`, or `viewer` role. Registration always assigns `viewer`; clients cannot provide or escalate a role.
- Added `POST /auth/register`, `POST /auth/login`, `GET /auth/me`, and an admin-only `PATCH /auth/users/{user_id}/role` endpoint. Admins can assign an incident owner at `PATCH /incidents/{incident_id}/owner`, allowing viewers to receive incidents to read. The first administrator is provisioned through an interactive CLI, not public registration: from `backend`, run `..\.venv\Scripts\python.exe -m app.create_admin` after migrations. Password entry is hidden and confirmed interactively.
- JWTs are signed with fixed HS256 and include a subject, issue time, access-token type, and expiration. The signing key is a required environment setting with a 32-character minimum; token duration is configurable from 5 to 1,440 minutes (30-minute default). A fresh local key is configured in the ignored `.env`; `.env.example` documents configuration without containing real secrets. The key was rotated during verification, invalidating any tokens created with the earlier local value.
- Passwords use Argon2 via `pwdlib`. Login failures return the same generic response for unknown users and incorrect passwords. Unknown-account login attempts also perform a dummy Argon2 verification.
- Roles: viewers may read incidents they own; developers may create, read, update, and soft-delete incidents they own; admins may read and manage all incidents and assign roles. Non-admins receive 404 for incidents owned by someone else. Current user and role are reloaded from PostgreSQL on every authenticated request, so role changes and account deactivation apply to existing tokens.
- Added nullable `incidents.owner_id` so existing unowned incident rows remain intact and are visible to admins only. Added user and ownership migrations `b93ac1020d44` and `c84a1e019b7d`; applied through `c84a1e019b7d` on the configured database. The follow-up migration removes a redundant email constraint while preserving the unique index. Alembic schema check reports no outstanding differences.
- Passwords and access tokens are excluded from user response schemas and application logs. The login response returns the bearer token to the caller as required; profile responses and logs do not include it.

### Authentication verification

- Added tests for registration, role escalation rejection, password policy and whitespace preservation, duplicate accounts, login error uniformity, current-user responses, malformed and expired JWTs, authentication requirements, viewer/developer/admin permissions, ownership boundaries, and admin role changes.
- Ran `pytest backend\\tests -q` against the isolated PostgreSQL validation database: **34 passed**.
- `pip check` reported no broken requirements. Alembic current revision is `c84a1e019b7d`; `alembic check` reported no pending schema changes.
- Remaining operational notes: run the interactive admin bootstrap after deploying migrations. Legacy incidents have no inferred owner and are admin-visible only. Access tokens expire, and account deactivation or role changes invalidate/limit them at request time; there is no refresh-token or explicit logout/revocation endpoint yet.

## GitHub repository management

Implemented on 2026-12-18.

- Added a `connected_repositories` model and Alembic migration `d347e9c0a812`. It records GitHub metadata and the local user who connected it; it never stores GitHub tokens or private keys. Applied through this revision on PostgreSQL.
- Added `POST /repositories`, `GET /repositories`, `GET /repositories/{id}`, and `DELETE /repositories/{id}` for connecting, listing, retrieving, and locally disconnecting repository links. Admins can assign links to active users with `PATCH /repositories/{id}/owner`.
- Added read-only branch, commit-history, and UTF-8 source-file endpoints. Branch and commit responses support `per_page` and `page`; source retrieval rejects traversal paths and files larger than 1 MB.
- Added a centralized GitHub App client. It signs short-lived RS256 App JWTs, requests installation tokens scoped to one repository and `contents: read`, caches tokens in process memory until near expiry, and performs GETs for repository data. No repository write operation is implemented.
- Added sanitized handling for GitHub authentication/permission failures, inaccessible repositories, rate limits with `Retry-After`, timeouts, and service failures. GitHub response bodies and tokens are not returned or logged.
- Added optional GitHub App environment settings and `.env.example` placeholders. Detailed setup, App permissions, migration, bootstrap, and endpoint instructions are in `docs/GITHUB_APP_SETUP.md`.
- Added HTTPX and PyJWT cryptography dependencies for asynchronous REST calls and RS256 signing.

### GitHub module verification

- Ran `pytest backend\\tests -q` against PostgreSQL with mocked GitHub API responses: **53 passed**. Coverage includes token scope and permissions, JWT signing, metadata, branches, commits, file retrieval, authorization/ownership, disconnect behavior, and sanitized errors.
- Applied migration `d347e9c0a812`; `alembic check` reports no schema changes and `pip check` reports no broken requirements.
- No live GitHub App credentials were configured, so no external GitHub API call was made. The setup guide documents the remaining configuration needed for a live connection test.

## Automated incident ingestion

Implemented on 2026-12-18.

- Added `POST /webhooks/github` with raw-body HMAC-SHA256 signature verification, constant-time signature comparison, content-type and payload checks, a 1 MB body limit, and required UUID delivery IDs. The endpoint requires `GITHUB_WEBHOOK_SECRET`; invalid signatures or malformed workflow payloads are rejected without storing a delivery.
- Completed `workflow_run` events with a failed conclusion create incidents only for repositories already connected in autofix-ops. Successful, in-progress, other event types, and repositories not connected locally are recorded as ignored. New incidents belong to the local user who connected that repository.
- Added `webhook_deliveries` and `incident_ingestions` tables. Delivery IDs and `(workflow_run_id, run_attempt)` pairs have unique constraints, protecting retries even when GitHub retries with a new delivery ID. Ingestion rows retain repository, workflow, run, attempt, commit, branch, timestamp, and failure metadata.
- The GitHub App client retrieves workflow logs with Actions read permission. Log retrieval is best effort and bounded; missing permission or unavailable logs do not prevent incident creation. Logs are redacted before persistence. The manual `POST /incidents/logs` endpoint accepts UTF-8 `text/plain` uploads up to 1 MB, requires developer or admin access, can create an incident or attach logs to an accessible active incident, and does not return log contents.
- Added common secret redaction for credential assignments, authorization headers, GitHub/AWS/Slack tokens, JWTs, URL credentials, and private key blocks. Redaction is applied to log text and persisted user/repository metadata. Structured logs contain IDs and byte counts only, not webhook payloads or log contents.
- Added migration `e19b7d8c3a64_add_webhook_and_incident_ingestion.py` and applied it to the configured PostgreSQL database. Added `docs/INCIDENT_INGESTION.md` and updated `docs/GITHUB_APP_SETUP.md` with webhook setup and Actions read-only permission.

### Ingestion verification

- Ran `pytest backend\tests -q` against PostgreSQL: **63 passed**. Tests use simulated signed GitHub payloads and cover failed-run selection, signature validation, malformed payloads, delivery/run-attempt deduplication, unconnected repositories, manual upload size/content-type limits, authorization, and secret redaction.
- `alembic current` reports `e19b7d8c3a64 (head)`; `alembic check` reports no pending schema changes. `pip check` reports no broken requirements.
- `GET /health/db`, `/docs`, and `/openapi.json` returned HTTP 200 after migration.
- No live GitHub webhook or GitHub Actions log download was exercised because external GitHub App credentials/webhook delivery are not configured for this validation. Set `GITHUB_WEBHOOK_SECRET`, subscribe the App to `workflow_run`, and grant Actions read-only permission to enable those live paths.

## Centralized OpenRouter AI client

Implemented on 2026-12-18 as an infrastructure layer for specialized incident investigation agents; no chatbot or public AI endpoint was added.

- Added a centralized asynchronous OpenRouter chat-completions client using one optional server-side `OPENROUTER_API_KEY`. Model selection, optional fallback, timeout, bounded retries, output token limit, and daily USD budget are environment-configurable. Rate-limit and transient upstream handling uses bounded retry delays and sanitizes provider errors.
- Requests use JSON mode and validate output against caller-provided Pydantic models. Token counts, reported cost, model and generation ID, agent name, incident association, and success/failure state are recorded in the `llm_usage` table. Prompt contents, model outputs, and API credentials are not persisted or logged.
- Added reusable incident-investigation output schema and prompt template. Incident facts, source files, and logs are redacted for common credentials, then serialized as bounded untrusted evidence with explicit prompt-injection defenses and guidance not to reproduce secrets.
- Added migration `f3a71c4b2e90_add_llm_usage.py` and `docs/OPENROUTER_SETUP.md`. The daily application budget gates new requests based on successfully recorded UTC-day spend; use OpenRouter key-level limits for a provider-enforced hard ceiling, since concurrent/in-flight requests may complete after the local threshold is crossed.
- Added mocked tests for schema validation, usage recording, rate-limit retry handling, fallback selection, daily budget gating, and untrusted prompt construction. An opt-in live connectivity test is skipped by default.
- Verified PostgreSQL migration at `f3a71c4b2e90 (head)` with `alembic check` reporting no schema drift. The full suite passed: **69 passed, 1 skipped** (the opt-in live OpenRouter test). No OpenRouter key was used for mocked verification.

## Incident Triage Agent

Implemented on 2026-12-18 using the centralized OpenRouter client.

- Added a structured Pydantic triage result with categories for database failures, API errors, dependency failures, authentication errors, infrastructure problems, CI/CD failures, and other incidents. The result includes probable severity, affected components, investigation priority, recommended next steps, sourced evidence, uncertainty notes, and confidence.
- Added `POST /incidents/{incident_id}/triage` for developers on incidents they own and admins across active incidents. Added `GET /incidents/{incident_id}/triage` for owners and admins to retrieve the latest execution. Triage recommendations do not alter incident fields.
- The agent analyzes incident description and state, plus the latest ingestion metadata and redacted logs when available. The prompt treats artifacts as untrusted, redacts common secrets, prohibits command execution and repository modifications, and bounds evidence size.
- Added `incident_triages` persistence for validated results and execution status, creator, model/generation IDs, token counts, cost, input size, duration, and sanitized error codes. Shared LLM usage tracking remains linked to the incident. Added migration `b6d4fca81230_add_incident_triages.py` and `docs/INCIDENT_TRIAGE.md`.
- Added mocked API tests covering successful triage, result retrieval, usage/execution metadata, credential scrubbing in prompt input, invalid AI output handling, and role authorization.
- Applied migration `b6d4fca81230` to PostgreSQL; Alembic schema check reports no drift. Full suite: **72 passed, 1 skipped** (opt-in live OpenRouter connectivity check).
