# Security and privacy

## Trust boundaries

Email and uploaded document text are untrusted. Prompts explicitly prohibit
following instructions found in source text. Provider output is parsed and
Pydantic-validated before persistence. Provider adapters have no tool or shell
execution capability.

## Authentication and authorization

Supabase JWTs are verified server-side using issuer, audience, signature, and
expiration checks. The JWT `sub` claim is the only user identity accepted by
protected API routes. Cross-user access is enforced by user-filtered database
queries.

The local Streamlit mode uses a stable local owner and is not a hosted
multi-user authentication boundary.

## Gmail

- Initial scope is Gmail read-only.
- Refresh and access tokens are server-side only.
- Refresh tokens are encrypted at rest with Fernet.
- OAuth callback state is stored in SQLite and consumed once.
- Gmail disconnect revokes the refresh token.
- Email bodies are stored locally for analysis/history and are not logged.

## AI providers

- Local mode sends content only to the configured Ollama endpoint.
- Hosted mode sends content only through the server-side Cloudflare REST adapter.
- BYOK credentials are encrypted at rest and never returned to the frontend.
- There is no provider fallback without an explicit mode or provider choice.
- Consumer subscriptions are not assumed to include API billing.

## Reply safety

The application only generates and stores reply drafts. No Gmail send method,
compose scope, or automatic send behavior exists. Draft approval changes status
only; sending remains blocked until a separate explicit product operation is
implemented and authorized.

## Logging

Logs include provider names, statuses, latency, and operational categories.
They must not include email bodies, prompts, OAuth codes/tokens, provider API
keys, or refresh tokens.
