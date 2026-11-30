# Sloth Inbox API

The FastAPI backend is started locally with:

```bash
uvicorn api:app --host 127.0.0.1 --port 8000
```

All `/v1/*` routes require `Authorization: Bearer <Supabase JWT>` when
`SUPABASE_URL` is configured. With no Supabase configuration, API identity uses
the local `local` owner only for local/development use.

## Endpoints

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/health` | Liveness check |
| GET | `/ready` | Database readiness |
| GET | `/v1/settings/ai` | Read AI execution preference |
| PUT | `/v1/settings/ai` | Set local, hosted, or BYOK mode |
| POST | `/v1/settings/byok` | Validate and encrypted-store a BYOK key |
| POST | `/v1/gmail/connect` | Create a Gmail OAuth authorization URL |
| GET | `/v1/gmail/callback` | Exchange an OAuth code and store a refresh token |
| POST | `/v1/gmail/disconnect` | Revoke and disconnect Gmail |
| POST | `/v1/gmail/sync` | Fetch and deduplicate Gmail messages |
| POST | `/v1/emails/analyze` | Analyze one validated email (persists when `id` is a stored email) |
| GET | `/v1/emails` | List the user's synchronized emails (newest first) |
| GET | `/v1/briefing` | Return a user-isolated briefing |
| POST | `/v1/emails/{email_id}/reply-draft` | Generate an approval-only reply draft |
| POST | `/v1/reply-drafts/{draft_id}/approve` | Approve a reply draft |
| POST | `/v1/reply-drafts/{draft_id}/reject` | Reject a reply draft |

No endpoint sends a draft or Gmail message. Sending requires a future explicit
approved send operation that is not currently implemented.

## Authorization and isolation

The backend verifies Supabase issuer, audience, signature, and expiration, and
uses the JWT `sub` claim as `user_id`. A request-supplied user ID is not
accepted as identity. Database queries for analyses, tasks, emails, briefs,
provider credentials, Gmail accounts, usage, and drafts require the verified
user ID.
