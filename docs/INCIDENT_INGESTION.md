# Incident ingestion

## GitHub Actions webhook

Configure the GitHub App webhook URL as `https://<your-api-host>/webhooks/github`, set the content type to `application/json`, and subscribe to **Workflow run**. Use the same random secret in the GitHub App settings and `GITHUB_WEBHOOK_SECRET` in the API environment. The secret must contain at least 32 characters. Restart the API after changing environment configuration.

The endpoint verifies GitHub's `X-Hub-Signature-256` against the exact request bytes before parsing the payload. It accepts only valid JSON workflow-run payloads up to 1 MB. Only `workflow_run` deliveries with action `completed` and conclusion `failure` for a repository connected in autofix-ops create an incident. Other valid deliveries are recorded as ignored. Delivery UUIDs and workflow run/attempt pairs have database uniqueness constraints, so retries do not create duplicate incidents.

The incident is owned by the user who connected the repository. The ingestion record stores repository and workflow identifiers, run number and attempt, commit SHA, branch, timestamps, failure metadata, and available logs. Log retrieval uses the GitHub App installation token with read-only Actions permission. Logs are best effort; an Actions permission or availability error does not prevent incident creation. Stored log text and user-provided metadata are scrubbed for common credential formats.

The endpoint requires the GitHub App to be installed on the repository and that repository to be connected through `POST /repositories` first. The App private key and webhook secret belong in deployment secrets or the ignored `.env`; never put their values in source control or request payloads.

## Manual log upload

Authenticated developers and admins can upload UTF-8 plain-text logs. The request body is limited to 1,000,000 bytes and logs are redacted before database storage. The endpoint never echoes log contents.

Upload a log and create an incident (PowerShell):

```powershell
$token = '<access-token>'
Get-Content -Raw .\diagnostic.log | curl.exe -sS -X POST `
  'http://localhost:8000/incidents/logs?title=Manual%20diagnostics&severity=high' `
  -H "Authorization: Bearer $token" `
  -H 'Content-Type: text/plain' `
  --data-binary '@-'
```

To attach logs to an existing incident, provide `incident_id` instead of `title`; a developer may attach only to an incident they own, while an admin can attach to any active incident. Optionally provide `repository_id` for a connected repository that the caller may access.

The API returns an ingestion status and incident ID, never the submitted text. Automated tests cover HMAC verification, malformed payloads, delivery and workflow retry deduplication, failed-run selection, redaction, size limits, and authorization.
