# Deployment and operations

## Supported local deployment

The existing Docker Compose setup runs Streamlit, Ollama, and SQLite locally.
The new API service can run beside it on loopback:

```bash
docker compose up --build
```

- Streamlit: `http://127.0.0.1:8501`
- FastAPI: `http://127.0.0.1:8000`
- Ollama: internal Compose network

Do not publish Ollama or the unauthenticated local SQLite API to the internet.
For hosted use, run the API behind HTTPS and configure Supabase JWT validation.

## Hosted AI

Use the server-side Cloudflare REST integration. Configure:

- `CF_ACCOUNT_ID`
- `CF_API_TOKEN`
- `CF_WORKERS_AI_MODEL`
- `CF_AI_TIMEOUT_SECONDS`
- `CF_AI_MAX_RETRIES`

No account ID or token is included in frontend code or `.env` examples.

## Hosted database

The current implementation preserves SQLite for local use. A production hosted
deployment can use PostgreSQL or Supabase only after applying a compatible
migration and updating `DocumentRepository` connection infrastructure. Existing
user ownership columns and parameterized queries provide the application boundary,
but SQLite itself is not a production multi-user isolation solution.

## Gmail launch

Configure a Google web OAuth client and `gmail.readonly`. Restricted Gmail scope
review requires Google OAuth verification for a public application. Development
testing can remain in the Google test-user allowlist. Revoke/disconnect,
refresh-token encryption, and callback state validation are implemented.

## Secrets

Set `SLOTH_ENCRYPTION_KEY` to a stable Fernet key in the deployment secret store.
Set Supabase, Google, Cloudflare, and BYOK values only in server environment
variables or platform secrets. Never commit `.env`, tokens, refresh tokens,
private keys, or a Fernet key.

## Backups

- Back up the SQLite database and sidecars while the application is stopped.
- Keep encrypted credential records with the database backup.
- Test restoration in a disposable environment.
- Rotating `SLOTH_ENCRYPTION_KEY` requires a credential re-encryption migration.

## Health and rollback

- `GET /health` confirms process liveness.
- `GET /ready` confirms SQLite availability.
- Pull requests run tests, lint, compile, dependency checks, and dependency audit.
- Deploy only to a protected staging/production environment.
- Roll back the application image and keep additive database migrations compatible;
  do not roll back or delete migration-added data as part of a normal rollback.
