import math
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv


class ConfigurationError(ValueError):
    """Raised when an environment setting is invalid."""


@dataclass(frozen=True)
class Settings:
    ollama_base_url: str
    ollama_model: str
    ollama_timeout_seconds: float
    max_document_size_mb: int
    database_path: Path
    document_input_dir: Path | None = None
    document_poll_interval_seconds: float = 30
    document_stability_seconds: float = 2
    document_recursive: bool = False
    document_max_attempts: int = 3
    ai_mode: str = "local"
    cloudflare_account_id: str = ""
    cloudflare_api_token: str = ""
    cloudflare_model: str = "@cf/meta/llama-3.1-8b-instruct"
    cloudflare_timeout_seconds: float = 60
    cloudflare_max_retries: int = 2
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    supabase_url: str = ""
    supabase_jwt_audience: str = "authenticated"
    supabase_jwt_issuer: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""
    encryption_key: str = ""
    hosted_daily_request_limit: int = 100
    hosted_monthly_request_limit: int = 2000
    hosted_max_email_chars: int = 50000
    hosted_max_batch_size: int = 25

    @property
    def max_document_size_bytes(self) -> int:
        return self.max_document_size_mb * 1024 * 1024

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()
        base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip()
        model = os.getenv("OLLAMA_MODEL", "qwen2.5:3b").strip()
        timeout_value = os.getenv("OLLAMA_TIMEOUT_SECONDS", "120")
        size_value = os.getenv("MAX_DOCUMENT_SIZE_MB", "5")
        database_path = os.getenv("DATABASE_PATH", "./data/sloth_ai.db").strip()
        document_input_dir = os.getenv("DOCUMENT_INPUT_DIR", "").strip()
        poll_interval_value = os.getenv("DOCUMENT_POLL_INTERVAL_SECONDS", "30")
        stability_value = os.getenv("DOCUMENT_STABILITY_SECONDS", "2")
        recursive_value = os.getenv("DOCUMENT_RECURSIVE", "false").strip().lower()
        max_attempts_value = os.getenv("DOCUMENT_MAX_ATTEMPTS", "3")
        ai_mode = os.getenv("AI_MODE", "local").strip().lower()
        cloudflare_account_id = os.getenv("CF_ACCOUNT_ID", "").strip()
        cloudflare_api_token = os.getenv("CF_API_TOKEN", "").strip()
        cloudflare_model = os.getenv(
            "CF_WORKERS_AI_MODEL", "@cf/meta/llama-3.1-8b-instruct"
        ).strip()
        try:
            cloudflare_timeout = float(
                os.getenv("CF_AI_TIMEOUT_SECONDS", "60")
            )
            cloudflare_retries = int(os.getenv("CF_AI_MAX_RETRIES", "2"))
        except (TypeError, ValueError) as exc:
            raise ConfigurationError(
                "CF_AI_TIMEOUT_SECONDS and CF_AI_MAX_RETRIES must be valid."
            ) from exc
        openai_api_key = os.getenv("OPENAI_API_KEY", "").strip()
        openai_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
        gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
        gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip()
        groq_api_key = os.getenv("GROQ_API_KEY", "").strip()
        groq_model = os.getenv(
            "GROQ_MODEL", "llama-3.3-70b-versatile"
        ).strip()
        supabase_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
        supabase_jwt_audience = os.getenv(
            "SUPABASE_JWT_AUDIENCE", "authenticated"
        ).strip()
        supabase_jwt_issuer = os.getenv("SUPABASE_JWT_ISSUER", "").strip()
        google_client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
        google_client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
        google_redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
        encryption_key = os.getenv("SLOTH_ENCRYPTION_KEY", "").strip()
        try:
            hosted_daily_limit = int(os.getenv("HOSTED_DAILY_REQUEST_LIMIT", "100"))
            hosted_monthly_limit = int(
                os.getenv("HOSTED_MONTHLY_REQUEST_LIMIT", "2000")
            )
            hosted_max_email_chars = int(
                os.getenv("HOSTED_MAX_EMAIL_CHARS", "50000")
            )
            hosted_max_batch_size = int(
                os.getenv("HOSTED_MAX_BATCH_SIZE", "25")
            )
        except (TypeError, ValueError) as exc:
            raise ConfigurationError("Hosted usage limits must be positive integers.") from exc

        if ai_mode not in {"local", "hosted", "byok"}:
            raise ConfigurationError("AI_MODE must be local, hosted, or byok.")
        if (
            not math.isfinite(cloudflare_timeout)
            or cloudflare_timeout <= 0
            or cloudflare_retries < 0
        ):
            raise ConfigurationError(
                "CF_AI_TIMEOUT_SECONDS and CF_AI_MAX_RETRIES must be valid."
            )
        if min(
            hosted_daily_limit,
            hosted_monthly_limit,
            hosted_max_email_chars,
            hosted_max_batch_size,
        ) <= 0:
            raise ConfigurationError("Hosted usage limits must be positive.")

        try:
            parsed_url = urlsplit(base_url)
            hostname = parsed_url.hostname
            port = parsed_url.port
        except ValueError as exc:
            raise ConfigurationError(
                "OLLAMA_BASE_URL must be a valid http:// or https:// URL."
            ) from exc
        if (
            parsed_url.scheme not in {"http", "https"}
            or not hostname
            or parsed_url.username is not None
            or parsed_url.password is not None
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ConfigurationError(
                "OLLAMA_BASE_URL must be a valid http:// or https:// URL without credentials."
            )
        if not model:
            raise ConfigurationError("OLLAMA_MODEL must not be empty.")
        if not database_path:
            raise ConfigurationError("DATABASE_PATH must not be empty.")

        try:
            timeout = float(timeout_value)
        except ValueError as exc:
            raise ConfigurationError(
                "OLLAMA_TIMEOUT_SECONDS must be a positive number."
            ) from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise ConfigurationError(
                "OLLAMA_TIMEOUT_SECONDS must be a positive number."
            )

        try:
            max_size = int(size_value)
        except ValueError as exc:
            raise ConfigurationError(
                "MAX_DOCUMENT_SIZE_MB must be a positive whole number."
            ) from exc
        if max_size <= 0:
            raise ConfigurationError(
                "MAX_DOCUMENT_SIZE_MB must be a positive whole number."
            )

        try:
            poll_interval = float(poll_interval_value)
            stability_seconds = float(stability_value)
        except ValueError as exc:
            raise ConfigurationError(
                "Document polling and stability intervals must be positive numbers."
            ) from exc
        if (
            not math.isfinite(poll_interval)
            or poll_interval <= 0
            or not math.isfinite(stability_seconds)
            or stability_seconds < 0
        ):
            raise ConfigurationError(
                "Document polling interval must be positive and stability seconds "
                "must be zero or greater."
            )
        if recursive_value not in {"true", "false"}:
            raise ConfigurationError("DOCUMENT_RECURSIVE must be true or false.")
        try:
            max_attempts = int(max_attempts_value)
        except ValueError as exc:
            raise ConfigurationError(
                "DOCUMENT_MAX_ATTEMPTS must be a positive whole number."
            ) from exc
        if max_attempts <= 0:
            raise ConfigurationError(
                "DOCUMENT_MAX_ATTEMPTS must be a positive whole number."
            )

        return cls(
            ollama_base_url=base_url,
            ollama_model=model,
            ollama_timeout_seconds=timeout,
            max_document_size_mb=max_size,
            database_path=Path(database_path).expanduser(),
            document_input_dir=(
                Path(document_input_dir).expanduser() if document_input_dir else None
            ),
            document_poll_interval_seconds=poll_interval,
            document_stability_seconds=stability_seconds,
            document_recursive=recursive_value == "true",
            document_max_attempts=max_attempts,
            ai_mode=ai_mode,
            cloudflare_account_id=cloudflare_account_id,
            cloudflare_api_token=cloudflare_api_token,
            cloudflare_model=cloudflare_model,
            cloudflare_timeout_seconds=cloudflare_timeout,
            cloudflare_max_retries=cloudflare_retries,
            openai_api_key=openai_api_key,
            openai_model=openai_model,
            gemini_api_key=gemini_api_key,
            gemini_model=gemini_model,
            groq_api_key=groq_api_key,
            groq_model=groq_model,
            supabase_url=supabase_url,
            supabase_jwt_audience=supabase_jwt_audience,
            supabase_jwt_issuer=(
                supabase_jwt_issuer or (f"{supabase_url}/auth/v1" if supabase_url else "")
            ),
            google_client_id=google_client_id,
            google_client_secret=google_client_secret,
            google_redirect_uri=google_redirect_uri,
            encryption_key=encryption_key,
            hosted_daily_request_limit=hosted_daily_limit,
            hosted_monthly_request_limit=hosted_monthly_limit,
            hosted_max_email_chars=hosted_max_email_chars,
            hosted_max_batch_size=hosted_max_batch_size,
        )
