import base64
import html
import logging
import re
from typing import Any
from urllib.parse import urlencode

import requests

logger = logging.getLogger(__name__)

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class GmailError(RuntimeError):
    pass


class GmailOAuthError(GmailError):
    pass


class GmailAPIError(GmailError):
    pass


class GmailClient:
    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        timeout_seconds: float = 30,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.timeout_seconds = timeout_seconds

    def authorization_url(self, state: str) -> str:
        if not self.client_id or not self.redirect_uri:
            raise GmailOAuthError(
                "Gmail OAuth is not configured: GOOGLE_CLIENT_ID and "
                "GOOGLE_REDIRECT_URI are required."
            )
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": GMAIL_READONLY_SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)

    def exchange_code(self, code: str) -> dict[str, Any]:
        if not code:
            raise GmailOAuthError("The Gmail OAuth callback did not include a code.")
        if not self.client_id or not self.client_secret:
            raise GmailOAuthError(
                "Gmail OAuth is not configured: GOOGLE_CLIENT_ID and "
                "GOOGLE_CLIENT_SECRET are required."
            )
        try:
            response = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "redirect_uri": self.redirect_uri,
                    "grant_type": "authorization_code",
                },
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.Timeout as exc:
            raise GmailOAuthError("Timed out while exchanging the Gmail OAuth code.") from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise GmailOAuthError(
                f"Google rejected the Gmail OAuth code (HTTP {status})."
            ) from exc
        except requests.RequestException as exc:
            raise GmailOAuthError("Could not exchange the Gmail OAuth code.") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("refresh_token"), str):
            raise GmailOAuthError(
                "Google did not return a refresh token. Reconnect Gmail and approve access."
            )
        return payload

    def refresh_access_token(self, refresh_token: str) -> str:
        if not refresh_token:
            raise GmailOAuthError("The stored Gmail refresh token is missing.")
        try:
            response = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.Timeout as exc:
            raise GmailOAuthError("Timed out while refreshing Gmail access.") from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            if status == 400:
                raise GmailOAuthError(
                    "Gmail authorization was revoked or expired. Reconnect Gmail."
                ) from exc
            raise GmailOAuthError(
                f"Could not refresh Gmail access (HTTP {status})."
            ) from exc
        except requests.RequestException as exc:
            raise GmailOAuthError("Could not refresh Gmail access.") from exc
        access_token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(access_token, str) or not access_token:
            raise GmailOAuthError("Google did not return a Gmail access token.")
        return access_token

    def revoke(self, refresh_token: str) -> None:
        try:
            requests.post(
                "https://oauth2.googleapis.com/revoke",
                params={"token": refresh_token},
                timeout=self.timeout_seconds,
            ).raise_for_status()
        except requests.RequestException as exc:
            raise GmailOAuthError("Could not revoke the Gmail authorization.") from exc

    def list_messages(
        self,
        access_token: str,
        *,
        page_token: str | None = None,
        max_results: int = 100,
    ) -> dict[str, Any]:
        return self._gmail_get(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages",
            access_token,
            params={
                "maxResults": max_results,
                **({"pageToken": page_token} if page_token else {}),
            },
        )

    def get_message(self, access_token: str, message_id: str) -> dict[str, Any]:
        return self._gmail_get(
            f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{message_id}",
            access_token,
            params={"format": "full"},
        )

    def _gmail_get(
        self,
        url: str,
        access_token: str,
        *,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            response = requests.get(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.Timeout as exc:
            raise GmailAPIError("Timed out while contacting the Gmail API.") from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            if status in {401, 403}:
                raise GmailOAuthError(
                    "Gmail authorization expired or was revoked. Reconnect Gmail."
                ) from exc
            if status == 429:
                raise GmailAPIError("Gmail API quota or rate limit reached.") from exc
            raise GmailAPIError(f"Gmail API returned HTTP {status}.") from exc
        except requests.RequestException as exc:
            raise GmailAPIError("Could not contact the Gmail API.") from exc
        if not isinstance(payload, dict):
            raise GmailAPIError("Gmail API returned an unexpected response.")
        return payload


def _header(message: dict[str, Any], name: str) -> str:
    for header in message.get("payload", {}).get("headers", []):
        if isinstance(header, dict) and str(header.get("name", "")).lower() == name.lower():
            value = header.get("value")
            if isinstance(value, str):
                return value
    return ""


def _decode_part(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data.encode("ascii")).decode("utf-8", "replace")
    except (ValueError, UnicodeDecodeError):
        return ""


def _extract_text(payload: dict[str, Any]) -> str:
    mime_type = payload.get("mimeType")
    body = payload.get("body")
    if mime_type == "text/plain" and isinstance(body, dict):
        data = body.get("data")
        if isinstance(data, str):
            return _decode_part(data).strip()
    parts = payload.get("parts")
    if isinstance(parts, list):
        plain_parts: list[str] = []
        html_parts: list[str] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            text = _extract_text(part)
            if text:
                if part.get("mimeType") == "text/html":
                    html_parts.append(text)
                else:
                    plain_parts.append(text)
        if plain_parts:
            return "\n".join(plain_parts).strip()
        if html_parts:
            text = "\n".join(html_parts)
            text = re.sub(r"<[^>]+>", " ", text)
            text = html.unescape(text)
            return re.sub(r"\s+", " ", text).strip()
    body = payload.get("body")
    if isinstance(body, dict):
        data = body.get("data")
        if isinstance(data, str):
            return _decode_part(data).strip()
    return ""


def normalize_gmail_message(message: dict[str, Any]) -> dict[str, object]:
    message_id = message.get("id")
    thread_id = message.get("threadId")
    payload = message.get("payload")
    if not isinstance(message_id, str) or not isinstance(payload, dict):
        raise GmailAPIError("Gmail message did not include an identifier or payload.")
    subject = _header(message, "Subject")
    sender = _header(message, "From")
    received_at = _header(message, "Date")
    body = _extract_text(payload)
    if not body:
        body = "(No readable plain-text body returned by Gmail.)"
    return {
        "gmail_message_id": message_id,
        "gmail_thread_id": thread_id if isinstance(thread_id, str) else None,
        "subject": subject or "(No subject)",
        "sender": sender or "(Unknown sender)",
        "received_at": received_at,
        "body": body,
        "label_ids": message.get("labelIds", []) if isinstance(message.get("labelIds"), list) else [],
    }
