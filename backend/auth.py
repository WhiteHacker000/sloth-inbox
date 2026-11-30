from functools import lru_cache
from typing import Any

import jwt
import requests
from fastapi import Header, HTTPException

from backend.config import Settings


class AuthError(RuntimeError):
    pass


@lru_cache(maxsize=4)
def _jwks(url: str) -> dict[str, Any]:
    response = requests.get(url, timeout=10)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
        raise AuthError("Supabase JWKS returned an unexpected response.")
    return payload


def verify_supabase_token(token: str, settings: Settings) -> str:
    if not settings.supabase_url:
        return "local"
    issuer = settings.supabase_jwt_issuer
    jwks_url = f"{settings.supabase_url}/auth/v1/.well-known/jwks.json"
    try:
        signing_key = jwt.PyJWKClient(jwks_url).get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256", "ES256"],
            audience=settings.supabase_jwt_audience,
            issuer=issuer or None,
        )
    except jwt.PyJWTError as exc:
        raise AuthError("The authentication token is invalid or expired.") from exc
    except requests.RequestException as exc:
        raise AuthError("Could not reach the authentication provider.") from exc
    subject = claims.get("sub")
    role = claims.get("role")
    if not isinstance(subject, str) or not subject:
        raise AuthError("The authentication token has no user subject.")
    if role not in {None, "authenticated"}:
        raise AuthError("The authentication token does not grant an application session.")
    return subject


def authenticated_user(
    settings: Settings,
    authorization: str | None = Header(default=None),
) -> str:
    if not settings.supabase_url:
        return "local"
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    token = authorization.split(" ", 1)[1].strip()
    try:
        return verify_supabase_token(token, settings)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
