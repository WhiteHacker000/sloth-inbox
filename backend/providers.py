import logging
import time
from typing import Any, Protocol

import requests

from backend.ai import OllamaClient
from backend.config import Settings

logger = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    pass


class ProviderUnavailableError(ProviderError):
    pass


class ProviderResponseError(ProviderError):
    pass


class AIProvider(Protocol):
    name: str

    def ensure_available(self) -> None: ...

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> str: ...


class CloudflareProvider:
    name = "cloudflare"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def ensure_available(self) -> None:
        if not self.settings.cloudflare_account_id:
            raise ProviderUnavailableError(
                "Hosted AI is not configured: CF_ACCOUNT_ID is missing."
            )
        if not self.settings.cloudflare_api_token:
            raise ProviderUnavailableError(
                "Hosted AI is not configured: CF_API_TOKEN is missing."
            )
        if not self.settings.cloudflare_model:
            raise ProviderUnavailableError(
                "Hosted AI is not configured: CF_WORKERS_AI_MODEL is missing."
            )

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        self.ensure_available()
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {"messages": messages}
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": json_schema,
            }

        url = (
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{requests.utils.quote(self.settings.cloudflare_account_id, safe='')}"
            f"/ai/run/{requests.utils.quote(self.settings.cloudflare_model, safe='@.-/')}"
        )
        headers = {
            "Authorization": f"Bearer {self.settings.cloudflare_api_token}",
            "Content-Type": "application/json",
        }
        last_error: Exception | None = None
        for attempt in range(self.settings.cloudflare_max_retries + 1):
            started = time.monotonic()
            try:
                response = requests.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=self.settings.cloudflare_timeout_seconds,
                )
                if response.status_code == 429:
                    raise ProviderUnavailableError(
                        "Cloudflare is rate limiting hosted AI requests."
                    )
                response.raise_for_status()
                envelope = response.json()
            except requests.Timeout as exc:
                last_error = exc
            except requests.ConnectionError as exc:
                last_error = exc
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else "unknown"
                raise ProviderUnavailableError(
                    f"Cloudflare Workers AI returned HTTP {status}."
                ) from exc
            except requests.exceptions.JSONDecodeError as exc:
                raise ProviderResponseError(
                    "Cloudflare Workers AI returned invalid JSON."
                ) from exc
            except requests.RequestException as exc:
                last_error = exc
            else:
                latency_ms = int((time.monotonic() - started) * 1000)
                logger.info(
                    "Hosted AI request completed provider=cloudflare "
                    "model=%s latency_ms=%s",
                    self.settings.cloudflare_model,
                    latency_ms,
                )
                if (
                    not isinstance(envelope, dict)
                    or envelope.get("success") is not True
                    or not isinstance(envelope.get("result"), dict)
                ):
                    raise ProviderResponseError(
                        "Cloudflare Workers AI returned an unexpected response."
                    )
                content = envelope["result"].get("response")
                if not isinstance(content, str) or not content.strip():
                    raise ProviderResponseError(
                        "Cloudflare Workers AI returned an empty response."
                    )
                return content.strip()
            if attempt < self.settings.cloudflare_max_retries:
                time.sleep(min(2**attempt, 4))
        raise ProviderUnavailableError(
            "Cloudflare Workers AI is unavailable or timed out."
        ) from last_error


class OpenAICompatibleProvider:
    name = "byok"

    def __init__(
        self,
        *,
        provider_name: str,
        api_key: str,
        model: str,
        base_url: str,
        timeout_seconds: float = 60,
    ) -> None:
        self.provider_name = provider_name
        self.name = provider_name
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def ensure_available(self) -> None:
        if not self.api_key:
            raise ProviderUnavailableError(
                f"{self.provider_name} BYOK credentials are missing."
            )

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        self.ensure_available()
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
        }
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "sloth_analysis",
                    "schema": json_schema,
                    "strict": True,
                },
            }
        try:
            response = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            envelope = response.json()
        except requests.Timeout as exc:
            raise ProviderUnavailableError(
                f"{self.provider_name} BYOK request timed out."
            ) from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise ProviderUnavailableError(
                f"{self.provider_name} BYOK returned HTTP {status}."
            ) from exc
        except requests.exceptions.JSONDecodeError as exc:
            raise ProviderResponseError(
                f"{self.provider_name} BYOK returned invalid JSON."
            ) from exc
        except requests.RequestException as exc:
            raise ProviderUnavailableError(
                f"{self.provider_name} BYOK request failed."
            ) from exc
        try:
            content = envelope["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderResponseError(
                f"{self.provider_name} BYOK returned an unexpected response."
            ) from exc
        if not isinstance(content, str) or not content.strip():
            raise ProviderResponseError(
                f"{self.provider_name} BYOK returned an empty response."
            )
        return content.strip()


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str, timeout_seconds: float = 60) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds

    def ensure_available(self) -> None:
        if not self.api_key:
            raise ProviderUnavailableError("Gemini BYOK credentials are missing.")

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        self.ensure_available()
        contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": prompt}]}]
        payload: dict[str, Any] = {"contents": contents}
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        if json_schema is not None:
            payload["generationConfig"] = {
                "responseMimeType": "application/json",
                "responseSchema": json_schema,
            }
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{requests.utils.quote(self.model, safe='.-')}:generateContent"
        )
        try:
            response = requests.post(
                url,
                headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            envelope = response.json()
        except requests.Timeout as exc:
            raise ProviderUnavailableError("Gemini BYOK request timed out.") from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise ProviderUnavailableError(
                f"Gemini BYOK returned HTTP {status}."
            ) from exc
        except requests.exceptions.JSONDecodeError as exc:
            raise ProviderResponseError("Gemini BYOK returned invalid JSON.") from exc
        except requests.RequestException as exc:
            raise ProviderUnavailableError("Gemini BYOK request failed.") from exc
        try:
            parts = envelope["candidates"][0]["content"]["parts"]
            content = "".join(
                part["text"] for part in parts if isinstance(part, dict) and "text" in part
            )
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderResponseError(
                "Gemini BYOK returned an unexpected response."
            ) from exc
        if not content.strip():
            raise ProviderResponseError("Gemini BYOK returned an empty response.")
        return content.strip()


class ProviderUnavailableSelectionError(ProviderUnavailableError):
    pass


def provider_for_mode(
    settings: Settings,
    mode: str,
    *,
    byok_provider: str | None = None,
    byok_api_key: str | None = None,
    byok_model: str | None = None,
) -> AIProvider:
    if mode == "local":
        return OllamaClient(settings)
    if mode == "hosted":
        return CloudflareProvider(settings)
    if mode != "byok":
        raise ProviderUnavailableSelectionError(
            "AI mode must be one of: local, hosted, byok."
        )

    provider_name = (byok_provider or "").strip().lower()
    if provider_name == "openai":
        return OpenAICompatibleProvider(
            provider_name="OpenAI",
            api_key=byok_api_key or settings.openai_api_key,
            model=byok_model or settings.openai_model,
            base_url="https://api.openai.com/v1",
        )
    if provider_name == "groq":
        return OpenAICompatibleProvider(
            provider_name="Groq",
            api_key=byok_api_key or settings.groq_api_key,
            model=byok_model or settings.groq_model,
            base_url="https://api.groq.com/openai/v1",
        )
    if provider_name == "gemini":
        return GeminiProvider(
            api_key=byok_api_key or settings.gemini_api_key,
            model=byok_model or settings.gemini_model,
        )
    raise ProviderUnavailableSelectionError(
        "BYOK provider must be openai, gemini, or groq."
    )
