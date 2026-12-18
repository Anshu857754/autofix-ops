# OpenRouter AI layer

The backend exposes a reusable asynchronous client for future specialized agents. It does not add a chat endpoint or store prompts and model responses. Configure the single server-side API key and model settings in the deployment environment:

- `OPENROUTER_API_KEY`: secret OpenRouter key; never expose it to a browser or client app.
- `OPENROUTER_MODEL`: primary model ID (default: `openai/gpt-4o-mini`).
- `OPENROUTER_FALLBACK_MODEL`: optional fallback model ID.
- `OPENROUTER_TIMEOUT_SECONDS`: request timeout, 0–180 seconds (default 45).
- `OPENROUTER_MAX_RETRIES`: bounded retries for timeouts, rate limits and transient upstream errors (default 2, maximum 5).
- `OPENROUTER_MAX_TOKENS`: maximum output token limit accepted by the client (default 2048).
- `OPENROUTER_DAILY_BUDGET_USD`: UTC-day cumulative successful spend threshold (default $5).

Apply the usage-ledger migration from the repository root in PowerShell:

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location) 'backend')
.\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head
```

Use `OpenRouterClient.complete_json(...)` from agent services. Callers provide an agent name, messages, and a Pydantic response model; the client uses its own session factory for budget checks and usage writes so it does not commit unrelated caller transactions. It requests JSON mode, validates the returned object locally, and records generation ID, selected model, token counts, cost and status in `llm_usage`. Prompts and completion text are intentionally not retained. Configure `incident_id` to tie usage to an incident. Retry delays honor `Retry-After` while staying under a fixed maximum; fallback is used only after retryable primary-model failures.

The daily budget compares recorded successful usage with the configured UTC-day threshold before sending a request. As with any post-billing usage ledger, a single in-flight request (or concurrent requests) can finish after the threshold is crossed; configure the OpenRouter key's own spending limit for a provider-enforced hard ceiling.

The reusable incident prompt builder redacts common credential patterns before serializing incident details, logs, and source files as evidence, then explicitly treats their contents as untrusted input. It bounds the serialized evidence to 120,000 characters. Keep repository artifacts and logs out of application logs and avoid passing unnecessary sensitive content to an external model.

The optional live connectivity test is skipped by default. To opt in, set `OPENROUTER_RUN_LIVE_TEST=1` and configure the API key and model; it sends one small request that may incur provider cost. Mocked tests run without external credentials.
