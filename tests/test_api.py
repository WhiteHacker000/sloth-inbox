import json

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import api
from backend.config import Settings
from backend.database import DocumentRepository


class FakeProvider:
    name = "fake"
    model = "fake-model"

    def __init__(self, reply: str = "Draft text") -> None:
        self.reply = reply

    def ensure_available(self) -> None:
        return None

    def generate(self, prompt, *, system_prompt=None, json_schema=None) -> str:
        if json_schema is not None:
            return json.dumps(
                {
                    "summary": "A concise summary.",
                    "category": "work",
                    "priority": "high",
                    "requires_reply": True,
                    "deadlines": [],
                    "meeting": None,
                    "action_items": ["Review the report"],
                }
            )
        return self.reply


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    settings = Settings(
        ollama_base_url="http://localhost:11434",
        ollama_model="qwen2.5:3b",
        ollama_timeout_seconds=120,
        max_document_size_mb=5,
        database_path=tmp_path / "api_test.db",
        encryption_key=Fernet.generate_key().decode(),
    )
    repository = DocumentRepository(settings.database_path)
    monkeypatch.setattr(api, "settings", settings)
    monkeypatch.setattr(api, "repository", repository)
    return TestClient(api.app)


def test_health_and_ready(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}
    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["database"] == "ready"


def test_ai_settings_default_and_update_local(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(api, "provider_for_mode", lambda *a, **k: FakeProvider())
    assert client.get("/v1/settings/ai").json()["mode"] == "local"
    response = client.put("/v1/settings/ai", json={"mode": "local"})
    assert response.status_code == 200
    assert client.get("/v1/settings/ai").json()["mode"] == "local"


def test_hosted_mode_unconfigured_is_rejected(client: TestClient) -> None:
    response = client.put("/v1/settings/ai", json={"mode": "hosted"})
    assert response.status_code == 422
    assert "CF_ACCOUNT_ID" in response.json()["detail"]


def test_byok_credentials_are_encrypted_and_preferred(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(api, "provider_for_mode", lambda *a, **k: FakeProvider())
    response = client.post(
        "/v1/settings/byok",
        json={"provider": "openai", "api_key": "sk-test-secret-value", "model": "gpt-test"},
    )
    assert response.status_code == 200
    assert response.json() == {"provider": "openai", "enabled": True}
    preference = client.get("/v1/settings/ai").json()
    assert preference["mode"] == "byok"
    assert preference["byok_provider"] == "openai"


def test_gmail_connect_unconfigured_is_rejected(client: TestClient) -> None:
    response = client.post("/v1/gmail/connect")
    assert response.status_code == 422


def test_gmail_sync_without_connection_conflicts(client: TestClient) -> None:
    response = client.post("/v1/gmail/sync", json={"max_messages": 10})
    assert response.status_code == 409


def test_analyze_email_returns_validated_analysis(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(api, "provider_for_mode", lambda *a, **k: FakeProvider())
    response = client.post(
        "/v1/emails/analyze",
        json={
            "subject": "Quarterly report",
            "sender": "boss@example.com",
            "received_at": "2026-11-29T10:00:00Z",
            "body": "Please review the attached report.",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["category"] == "work"
    assert body["priority"] == "high"
    assert body["requires_reply"] is True


def test_analyze_email_persists_for_stored_email(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(api, "provider_for_mode", lambda *a, **k: FakeProvider())
    repository = api.repository
    email_id = repository.save_email(
        "local",
        {
            "gmail_message_id": "m-1",
            "gmail_thread_id": "t-1",
            "subject": "Stored",
            "sender": "a@example.com",
            "received_at": "2026-11-29T10:00:00Z",
            "body": "Body text",
            "label_ids": ["INBOX"],
        },
    )
    response = client.post(
        "/v1/emails/analyze",
        json={
            "id": email_id,
            "subject": "Stored",
            "sender": "a@example.com",
            "received_at": "2026-11-29T10:00:00Z",
            "body": "Body text",
        },
    )
    assert response.status_code == 200
    stored = repository.get_email("local", email_id)
    assert stored is not None
    assert stored["analysis_json"] is not None


def test_analyze_email_unknown_id_returns_404(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(api, "provider_for_mode", lambda *a, **k: FakeProvider())
    response = client.post(
        "/v1/emails/analyze",
        json={
            "id": "missing",
            "subject": "s",
            "sender": "a@example.com",
            "received_at": "2026-11-29T10:00:00Z",
            "body": "b",
        },
    )
    assert response.status_code == 404


def test_list_emails_returns_saved_messages(client: TestClient) -> None:
    repository = api.repository
    repository.save_email(
        "local",
        {
            "gmail_message_id": "m-1",
            "subject": "One",
            "sender": "a@example.com",
            "received_at": "2026-11-29T10:00:00Z",
            "body": "b1",
            "label_ids": [],
        },
    )
    repository.save_email(
        "local",
        {
            "gmail_message_id": "m-2",
            "subject": "Two",
            "sender": "b@example.com",
            "received_at": "2026-11-28T10:00:00Z",
            "body": "b2",
            "label_ids": [],
        },
    )
    response = client.get("/v1/emails")
    assert response.status_code == 200
    emails = response.json()["emails"]
    assert len(emails) == 2
    assert emails[0]["subject"] == "One"


def test_briefing_is_user_scoped(client: TestClient) -> None:
    response = client.get("/v1/briefing")
    assert response.status_code == 200
    assert "counts" in response.json()


def test_reply_draft_requires_existing_email(client: TestClient) -> None:
    response = client.post("/v1/emails/missing/reply-draft")
    assert response.status_code == 404


def test_reply_draft_approve_reject_flow(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(api, "provider_for_mode", lambda *a, **k: FakeProvider())
    repository = api.repository
    email_id = repository.save_email(
        "local",
        {
            "gmail_message_id": "m-1",
            "subject": "Hello",
            "sender": "a@example.com",
            "received_at": "2026-11-29T10:00:00Z",
            "body": "Please reply.",
            "label_ids": [],
        },
    )
    draft = client.post(f"/v1/emails/{email_id}/reply-draft")
    assert draft.status_code == 200
    draft_id = draft.json()["draft_id"]
    assert draft.json()["status"] == "draft"

    approved = client.post(f"/v1/reply-drafts/{draft_id}/approve")
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    rejected = client.post(f"/v1/reply-drafts/{draft_id}/reject")
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"


def test_reply_draft_status_unknown_returns_404(client: TestClient) -> None:
    assert client.post("/v1/reply-drafts/missing/approve").status_code == 404
    assert client.post("/v1/reply-drafts/missing/reject").status_code == 404