# Incident Triage Agent

The Incident Triage Agent is an advisory-only workflow built on the shared OpenRouter client. It classifies incidents as database failures, API errors, dependency failures, authentication errors, infrastructure problems, CI/CD failures, or other. It estimates severity and investigation priority, identifies affected components, and returns evidence, uncertainty, confidence, and recommended next steps.

The agent receives the incident description and current status/severity plus the latest ingestion metadata and redacted logs, when available. Inputs are treated as untrusted evidence and credential patterns are scrubbed before prompt construction. The agent has no command execution or GitHub write client and is instructed not to execute commands or modify files or repositories. Triage recommendations do not change incident severity or status.

## API

- `POST /incidents/{incident_id}/triage` starts a new triage execution. Developers may triage incidents they own; admins may triage any active incident.
- `GET /incidents/{incident_id}/triage` returns the latest persisted execution result. Owners may read their result; admins may read any active incident's result.

Each execution is persisted, including status, validated analysis JSON, selected model, generation ID, token usage, cost, input size, duration, creator, and sanitized failure code. The shared `llm_usage` ledger records the associated model call. Failed or schema-invalid model output is stored as a failed execution and is not returned as a successful analysis.

Apply migrations before using these endpoints. Configure `OPENROUTER_API_KEY` and the model settings described in `OPENROUTER_SETUP.md`.
