"""Epic Backend-OAuth2: client_credentials mit JWT-Client-Assertion.

Entspricht dem Bruno-Preflight: RS256-signierte Assertion
(iss = sub = Client-ID, aud = Token-URL, jti = UUID, 5 Minuten gültig,
kid im Header) wird gegen den Epic-Token-Endpunkt getauscht. Das
Access-Token wird gecacht und 60 Sekunden vor Ablauf erneuert.
"""

import logging
import os
import threading
import time
import uuid

import jwt
import requests

logger = logging.getLogger(__name__)

DEFAULT_TOKEN_URL = "https://fhir.epic.com/interconnect-fhir-oauth/oauth2/token"
CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
ASSERTION_LIFETIME_SECONDS = 300
TOKEN_REFRESH_MARGIN_SECONDS = 60

_lock = threading.Lock()
_cache: dict = {"token": None, "expires_at": 0.0}


class EpicOAuthError(RuntimeError):
    """Epic-Token konnte nicht beschafft werden."""


def _config() -> dict:
    return {
        "client_id": os.getenv("EPIC_FHIR_CLIENT_ID") or "",
        "token_url": os.getenv("EPIC_FHIR_TOKEN_URL") or DEFAULT_TOKEN_URL,
        "private_key_path": os.getenv("EPIC_PRIVATE_KEY_PATH") or "",
        "key_id": os.getenv("EPIC_JWKS_KID") or "epic-key-1",
    }


def epic_oauth_configured() -> bool:
    config = _config()
    return bool(config["client_id"] and config["private_key_path"])


def _client_assertion(config: dict) -> str:
    with open(config["private_key_path"], "r", encoding="utf-8") as handle:
        private_key = handle.read()
    now = int(time.time())
    return jwt.encode(
        {
            "iss": config["client_id"],
            "sub": config["client_id"],
            "aud": config["token_url"],
            "jti": str(uuid.uuid4()),
            "iat": now,
            "exp": now + ASSERTION_LIFETIME_SECONDS,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": config["key_id"]},
    )


def _fetch_token(config: dict) -> tuple[str, float]:
    response = requests.post(
        config["token_url"],
        data={
            "grant_type": "client_credentials",
            "client_assertion_type": CLIENT_ASSERTION_TYPE,
            "client_assertion": _client_assertion(config),
        },
        headers={"Accept": "application/json"},
        timeout=30,
    )
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code != 200 or not body.get("access_token"):
        raise EpicOAuthError(
            f"Epic-Token-Abruf fehlgeschlagen: HTTP {response.status_code} "
            f"{body.get('error', '')} {body.get('error_description', '')}".strip()
        )
    expires_in = float(body.get("expires_in") or ASSERTION_LIFETIME_SECONDS)
    logger.info(
        "Epic access token obtained (scope=%s, expires_in=%ss)",
        body.get("scope"), body.get("expires_in"),
    )
    return body["access_token"], time.time() + expires_in - TOKEN_REFRESH_MARGIN_SECONDS


def epic_access_token() -> str:
    """Gültiges Epic-Access-Token aus dem Cache oder frisch vom IdP."""
    if not epic_oauth_configured():
        raise EpicOAuthError(
            "Epic-OAuth nicht konfiguriert (EPIC_FHIR_CLIENT_ID/EPIC_PRIVATE_KEY_PATH)"
        )
    with _lock:
        if _cache["token"] and time.time() < _cache["expires_at"]:
            return _cache["token"]
        token, expires_at = _fetch_token(_config())
        _cache["token"] = token
        _cache["expires_at"] = expires_at
        return token


def reset_token_cache() -> None:
    with _lock:
        _cache["token"] = None
        _cache["expires_at"] = 0.0
