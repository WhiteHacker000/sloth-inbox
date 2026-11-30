# Sloth Inbox — Implementation Report

## 1. Executive summary

Sloth Inbox evolved from a local-only document/Ollama intelligence tool into a
modular-monolith email intelligence platform with a pluggable AI provider layer.
The existing Ollama document pipeline, SQLite repository, analyzer, briefing, and
worker are preserved. New capabilities add a FastAPI backend, Supabase JWT
authentication, Gmail OAuth (read-only) synchronization, a provider abstraction
with Cloudflare Workers AI (hosted), Ollama (local), and BYOK (OpenAI/Gemini/
Groq) adapters, encrypted credential storage, per-user usage accounting, and
reply-draft approval (no automatic sending).

All work is backed by mocked automated tests. This session fixed a provider
contract bug (`OllamaClient` missing `ensure_available`), removed a duplicate CI
step, added the previously untested FastAPI layer under test, and connected
stored-email analysis persistence.

- **Automated tests:** 144 passed (`python -m pytest -q`).
- **Lint:** `ruff check .` clean.
- **Compile:** `compileall` clean.
- **Dependencies:** `pip check` reports no broken requirements.

## 2. Final architecture

```text
Streamlit UI (app.py)            FastAPI API (api.py)
        |                                |
        +-----------+--------------------+
                    |
        backend.providers (AIProvider contract)
        |-- OllamaClient        (local)
        |-- CloudflareProvider  (hosted, server-side REST)
        |-- OpenAICompatible / Gemini (BYOK)
                    |
        backend.analyzer (prompt + Pydantic validation)
                    |
        backend.database.DocumentRepository (SQLite, user-owned)
        |-- analyses/tasks (existing, + user_id)
        |-- emails/email_analyses/sync_state/reply_drafts
        |-- gmail_accounts/provider_configs/ai_preferences/hosted_usage
                    |
        backend.gmail (OAuth + Gmail REST), backend.auth (Supabase JWT),
        backend.secrets (Fernet), backend.briefing, backend.document_monitor/worker
```

The architecture remains a modular monolith; no microservices, queues, or
separate hosted Worker were introduced. Cloudflare is used only as a server-side
REST inference provider.

## 3. Phase-wise status

| Phase | Status |
| --- | --- |
| Phase 1 — Audit, architecture, CI foundation | COMPLETE AND VERIFIED (docs + CI workflow present; tests/lint/compile verified locally) |
| Phase 2 — Multi-user AI platform | IMPLEMENTED — EXTERNAL VERIFICATION REQUIRED (Gmail/Cloudflare/BYOK/Supabase need real credentials) |
| Phase 3 — Security, CI/CD, deployment, release | IMPLEMENTED — EXTERNAL VERIFICATION REQUIRED (CI/CD defined; not executed on GitHub from this environment) |

## 4. Files created

- `api.py` — FastAPI backend (health/ready, AI settings, BYOK, Gmail, analyze, emails list, briefing, reply drafts).
- `backend/auth.py` — Supabase JWT verification and user dependency.
- `backend/gmail.py` — Gmail OAuth 2.0 + Gmail REST client and MIME normalization.
- `backend/providers.py` — Provider contract and Cloudflare/OpenAI-compatible/Gemini adapters + mode selection.
- `backend/secrets.py` — Fernet encryption/decryption for stored credentials.
- `tests/test_api.py` — FastAPI endpoint tests (mocked providers).
- `tests/test_gmail.py` — Gmail normalization tests.
- `tests/test_providers.py` — Provider adapter tests (mocked HTTP).
- `docs/SYSTEM_DESIGN.md`, `docs/CODEBASE_AUDIT.md`, `docs/API.md`, `docs/SECURITY.md`, `docs/DEPLOYMENT.md`.
- `Dockerfile`, `.dockerignore`, `compose.yaml`, `pyproject.toml`.
- `docs/IMPLEMENTATION_REPORT.md` (this file).

## 5. Files modified

- `backend/ai.py` — `OllamaClient` now satisfies the provider contract (`name`, `model`, `ensure_available`).
- `backend/database.py` — user-owned migrations; gmail/emails/analyses/sync/usage/drafts methods; `list_emails`.
- `backend/config.py` — typed env settings for AI modes, Cloudflare, BYOK, Supabase, Gmail, encryption, usage limits.
- `backend/analyzer.py` — `analyze_email` accepts `EmailInput` and an optional provider client.
- `backend/briefing.py` — user-scoped briefing data.
- `backend/schemas.py` — `EmailInput`, `EmailAnalysis` and related strict models.
- `app.py` — AI mode selector (local/hosted/byok) wired to the provider layer.
- `.github/workflows/tests.yml` — added lint/compile/dependency/audit; removed duplicate compile step.
- `requirements.txt` — added `httpx` (test client) and existing runtime deps.
- `.env.example` — documented all new environment variables.
- Existing tests updated for the new signatures/behavior.

## 6. Database changes

Additive only; existing `analyses`/`tasks` gain a `user_id` column defaulting to
`'local'` via `ALTER TABLE ... ADD COLUMN` guarded by `PRAGMA table_info`.
New tables: `ai_preferences`, `provider_configs`, `gmail_accounts`, `emails`,
`email_analyses`, `sync_state`, `hosted_usage`, `reply_drafts` (all
`CREATE TABLE IF NOT EXISTS`, with user-scoped indexes). No existing data is
dropped or rewritten.

## 7. API endpoints

`GET /health`, `GET /ready`, `GET/PUT /v1/settings/ai`,
`POST /v1/settings/byok`, `POST /v1/gmail/connect`, `GET /v1/gmail/callback`,
`POST /v1/gmail/disconnect`, `POST /v1/gmail/sync`,
`POST /v1/emails/analyze` (persists when `id` references a stored email),
`GET /v1/emails`, `GET /v1/briefing`,
`POST /v1/emails/{email_id}/reply-draft`,
`POST /v1/reply-drafts/{draft_id}/approve|reject`. No endpoint sends mail.

## 8. Cloudflare Workers AI integration

Server-side REST: `POST https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}`
with `Authorization: Bearer {CF_API_TOKEN}`. Account ID, token, model, timeout,
and retry count are environment-driven and never hardcoded. Responses are checked
for `success`/`result.response`, with timeouts, bounded retries, 429/HTTP error
handling, and JSON validation. No separate Cloudflare Worker is deployed.

## 9. Ollama integration status

COMPLETE AND VERIFIED (existing behavior preserved; `OllamaClient` now also
implements the provider contract). Local inference works without cloud
credentials.

## 10. BYOK provider status

IMPLEMENTED — EXTERNAL VERIFICATION REQUIRED. OpenAI-compatible (OpenAI, Groq)
and Gemini REST adapters behind the common contract. Keys are encrypted at rest
(Fernet) and never returned to the frontend. Connectivity is validated before a
key is stored. API billing is distinct from consumer subscriptions.

## 11. Gmail OAuth and synchronization status

IMPLEMENTED — EXTERNAL VERIFICATION REQUIRED. Google OAuth 2.0 web flow with
`gmail.readonly` only, backend code exchange, encrypted refresh-token storage,
access-token refresh, paginated message listing, MIME normalization, and
deduplication on `(user_id, gmail_message_id)`. Disconnect revokes the token.
Callback state is single-use. Incremental history-ID/push sync is designed for
but not yet implemented.

## 12. Authentication and authorization status

IMPLEMENTED — EXTERNAL VERIFICATION REQUIRED. Supabase JWT verified server-side
(issuer/audience/signature/expiration); `sub` is the only accepted identity.
With no Supabase config, identity is the local `local` owner (development only).
All user data queries are user-filtered.

## 13. CI/CD workflow

`.github/workflows/tests.yml` installs deps and runs pytest, ruff, compileall,
`pip check`, and `pip_audit` on push/PR. It requires no real Gmail/Cloudflare/
Supabase credentials or large models (providers/Gmail are mocked). Deployment is
manual/protected; no auto-deploy to production.

## 14. Security improvements

Server-side JWT verification, encrypted credentials, read-only Gmail scope,
single-use OAuth state, user-scoped queries, untrusted-email prompt framing,
strict Pydantic output validation, no automatic send, and no credential/email
logging.

## 15. Cost-control mechanisms

Configurable per-user daily/monthly hosted request limits, max email size, max
batch size, bounded retries, deduplication, and hosted usage/latency recording.
No unverified pricing is hardcoded.

## 16. Deployment instructions

Local: `docker compose up --build` (Streamlit 8501, FastAPI 8000, Ollama
internal). Hosted: run the API behind HTTPS with Supabase, Google, Cloudflare,
and `SLOTH_ENCRYPTION_KEY` in platform secrets. See `docs/DEPLOYMENT.md`.

## 17. Environment variables

See `.env.example`: `AI_MODE`, `CF_*`, `OPENAI_*`, `GEMINI_*`, `GROQ_*`,
`SUPABASE_*`, `GOOGLE_*`, `SLOTH_ENCRYPTION_KEY`, `HOSTED_*`, plus existing
`OLLAMA_*`, `DATABASE_PATH`, `DOCUMENT_*`, `MAX_DOCUMENT_SIZE_MB`.

## 18. Test commands and actual results

- `python -m pytest -q` → 144 passed.
- `ruff check .` → All checks passed.
- `python -m compileall -q api.py app.py main.py backend tests test_ai.py` → OK.
- `pip check` → No broken requirements.

## 19. Known limitations

- Hosted/BYOK/Gmail/Supabase paths are not externally verified (no credentials).
- No real end-to-end Gmail sync has been run.
- SQLite is not a production multi-user isolation boundary; PostgreSQL/Supabase
  migration is documented but not implemented.
- Incremental Gmail history sync and push notifications are not implemented.
- Reply sending is intentionally not implemented.
- CI is defined but was not executed on GitHub from this environment.

## 20. Manual steps requiring credentials or external approval

1. Create Supabase project; set `SUPABASE_URL`/audience/issuer.
2. Create Google OAuth web client; set `GOOGLE_*`; complete restricted-scope
   verification before public launch.
3. Create Cloudflare API token; set `CF_*`.
4. Provide BYOK keys and set `SLOTH_ENCRYPTION_KEY` (stable Fernet key).
5. Run one real Gmail connect + sync + analyze in a controlled dev environment.
6. Configure protected staging/production deployment and secrets.