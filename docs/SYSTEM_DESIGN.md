# Sloth Inbox system design

## Target architecture

```text
Streamlit UI / API client
        |
FastAPI backend + Streamlit local entry point
        |
Authentication (Supabase JWT) + authorization
        |
Application services
   |-- Gmail connector
   |-- Email ingestion and normalization
   |-- Background synchronization
   |-- AI provider selection
   |-- Analysis and Pydantic validation
   |-- Daily briefing / task services
        |
SQLite (local mode) or migrated hosted SQLite/PostgreSQL-compatible repository
```

The application remains a modular monolith. The existing Ollama document pipeline is preserved as the local provider. No microservice, queue, or separate hosted Worker is required.

## Provider abstraction

Business logic uses a provider contract with `generate`, `ensure_available`, and provider metadata. Provider adapters are isolated:

- **Local:** existing Ollama REST client
- **Hosted:** server-side Cloudflare Workers AI REST API
- **BYOK:** OpenAI-compatible REST and Gemini REST adapters

Provider credentials are not sent to the Streamlit browser or exposed in API responses.

## Cloudflare integration

The simplest verified integration for this Python backend is the server-side Cloudflare REST API:

```text
POST https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}
Authorization: Bearer {api_token}
```

The account ID, API token, timeout, and model are environment-driven. The API credential remains in backend configuration only.

## Gmail integration

Gmail uses Google OAuth 2.0 web application authorization and REST API calls. Initial scope is only `https://www.googleapis.com/auth/gmail.readonly`. Access and refresh tokens are encrypted before SQLite persistence. Refresh tokens are never returned by API routes.

The ingestion pipeline lists message IDs with pagination, retrieves metadata and content, normalizes MIME content, deduplicates on Gmail message ID, and stores sync state. It does not send or delete mail.

## Authentication

Hosted API routes verify a Supabase JWT, check issuer/audience/expiration/signature, and derive `sub` as the owning user ID. Frontend-supplied user IDs are never accepted as authorization identity.

Local SQLite mode retains a stable `local` owner to preserve existing behavior. Local mode must not be described as a multi-user security boundary.

## Processing and privacy

- Email bodies are prompt input only and are not logged.
- Provider mode is explicit and no fallback crosses provider boundaries without the user's selection.
- Analysis output is parsed and validated before persistence.
- Incoming email text is wrapped as untrusted source material.
- Reply drafts are persisted as drafts only; sending requires a separate explicit approval.

## Persistence

Existing `analyses` and `tasks` remain compatible. New migrations add user ownership and provider, Gmail, email, usage, sync, and reply-draft tables. `CREATE TABLE IF NOT EXISTS` and additive `ALTER TABLE` operations preserve existing records.

## Operational behavior

- FastAPI health and readiness endpoints report process/database/provider status.
- Hosted requests use timeouts and bounded retries.
- Per-user daily/monthly quotas and request limits are configurable.
- Email content size and batch limits are enforced.
- Sync failures are recorded with non-sensitive categories.
