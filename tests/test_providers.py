from types import SimpleNamespace

import pytest
import requests

from backend.config import Settings
from backend.providers import (
    CloudflareProvider,
    GeminiProvider,
    OpenAICompatibleProvider,
    ProviderResponseError,
)


def test_cloudflare_uses_backend_rest_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings.from_env()
    settings = Settings(
        **{
            **settings.__dict__,
            "cloudflare_account_id": "account123",
            "cloudflare_api_token": "secret-token",
            "cloudflare_model": "@cf/test/model",
        }
    )
    calls: dict[str, object] = {}

    def post(url: str, **kwargs: object) -> SimpleNamespace:
        calls["url"] = url
        calls["kwargs"] = kwargs
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"success": True, "result": {"response": '{"summary":"OK"}'}},
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr(requests, "post", post)
    provider = CloudflareProvider(settings)
    provider.ensure_available()

    assert provider.generate("Analyze", system_prompt="Be careful") == '{"summary":"OK"}'
    assert "/accounts/account123/ai/run/@cf/test/model" in str(calls["url"])
    assert calls["kwargs"]["headers"]["Authorization"] == "Bearer secret-token"


def test_cloudflare_rejects_empty_or_malformed_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings.from_env()
    settings = Settings(
        **{
            **settings.__dict__,
            "cloudflare_account_id": "account123",
            "cloudflare_api_token": "secret-token",
        }
    )
    monkeypatch.setattr(
        requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {"success": True, "result": {"response": "  "}},
            raise_for_status=lambda: None,
        ),
    )

    with pytest.raises(ProviderResponseError, match="empty response"):
        CloudflareProvider(settings).generate("Analyze")


def test_openai_compatible_provider_extracts_chat_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {
                "choices": [{"message": {"content": '{"summary":"Done"}'}}]
            },
            raise_for_status=lambda: None,
        ),
    )
    provider = OpenAICompatibleProvider(
        provider_name="OpenAI",
        api_key="test-key",
        model="gpt-test",
        base_url="https://api.openai.com/v1",
    )
    assert provider.generate("Analyze") == '{"summary":"Done"}'


def test_gemini_provider_extracts_generated_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        requests,
        "post",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {
                "candidates": [
                    {"content": {"parts": [{"text": '{"summary":"Gemini"}'}]}}
                ]
            },
            raise_for_status=lambda: None,
        ),
    )
    provider = GeminiProvider("test-key", "gemini-test")
    assert provider.generate("Analyze") == '{"summary":"Gemini"}'
