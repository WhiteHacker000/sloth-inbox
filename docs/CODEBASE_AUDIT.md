# Sloth Inbox codebase audit

## Baseline

- **Date:** 2026-11-29
- **Baseline tests:** 124 passed with `./.venv/bin/python -m pytest -q`
- **Baseline compile:** passed with `./.venv/bin/python -m compileall -q app.py main.py backend tests test_ai.py`
- **Language/runtime:** Python 3.14 in the repository virtualenv
- **UI:** Streamlit
- **Persistence:** SQLite
- **AI:** local Ollama REST API
- **Deployment:** local Docker Compose and Docker image

## Existing architecture

The application is a modular monolith for document intelligence rather than an implemented email inbox:

```text
Streamlit app
  -> document service (TXT/PDF/DOCX)
  -> analyzer
  -> Ollama REST client
  -> strict Pydantic validation
  -> SQLite repository
  -> task/briefing services

Separate worker process
  -> stable-file polling
  -> SHA-256 de-duplication
  -> bounded retry/lease state
  -> same analyzer and SQLite repository
```

## Verified existing modules

| Module | Responsibility |
| --- | --- |
| `app.py` | Streamlit dashboard and local user interaction |
| `backend/ai.py` | Ollama model listing/generation and `ask_qwen` compatibility API |
| `backend/analyzer.py` | Prompt orchestration, bounded correction, grounded output validation |
| `backend/briefing.py` | Database-derived briefing and conservative deadline classification |
| `backend/config.py` | Typed environment configuration and startup validation |
| `backend/database.py` | SQLite schema, transactions, analyses, tasks, automation state |
| `backend/document_monitor.py` | Stable polling, retry, leases, and de-duplication |
| `backend/document_service.py` | In-memory TXT/PDF/DOCX extraction |
| `backend/parser.py` | Legacy JSON sample-email loader |
| `backend/prompts.py` | Untrusted-source document prompts |
| `backend/schemas.py` | Strict Pydantic document models |
| `backend/task_service.py` | Task status operations |
| `backend/worker.py` | Separate document-worker entry point |

## Existing strengths

- 124 passing tests with mock providers.
- Strict Pydantic response validation and bounded retry.
- Source evidence grounding for extracted dates.
- Transactional SQLite writes.
- Hash-based document de-duplication.
- Separate, resumable worker process.
- Explicitly local-only inference in the current UI.
- Configuration, database, and file validation already implemented as testable modules.

## Technical debt and gaps

1. No authentication or user-management system.
2. No Gmail OAuth or Gmail API synchronization.
3. No hosted AI provider or provider abstraction.
4. No BYOK provider credential management.
5. No backend HTTP API boundary; all application logic is invoked from Streamlit.
6. SQLite tables have no user ownership.
7. Email parsing exists only as sample-data compatibility code.
8. No hosted usage, quota, or provider latency accounting.
9. No production readiness endpoint or structured operational metrics.
10. CI only runs tests and compilation; it does not cover lint, format, dependency checks, or deployment validation.
11. Docker files are present but untracked and must be retained and documented rather than assumed.

## Security concerns to address

- Add authenticated API routes and derive user identity only from verified backend tokens.
- Encrypt Gmail and BYOK credentials at rest.
- Prevent cross-user database access.
- Keep credentials and email bodies out of logs.
- Validate OAuth state and callback parameters.
- Restrict Gmail scope to `gmail.readonly`.
- Require explicit approval before any reply send capability is added.
- Treat all model and email input as untrusted.

## Implementation sequence

1. Preserve and document the document/Ollama baseline.
2. Add environment fields and provider adapters.
3. Add migration-compatible user-owned database tables.
4. Add Supabase JWT verification and protected FastAPI routes.
5. Add Gmail OAuth and synchronization.
6. Add usage quotas and health checks.
7. Integrate hosted/local/BYOK choice into the existing Streamlit UI without breaking local mode.
8. Expand tests and CI, then document external verification requirements.
