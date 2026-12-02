"""Secure persistence for external delivery credentials.

Credentials are stored as a small JSON document in the operating system's
credential vault through ``keyring``.  They are never written to project data
or returned to the frontend with secret fields intact.
"""

from __future__ import annotations

import json
import os
from typing import Any

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE_NAME = "ScanSplitter delivery"

DELIVERY_CREDENTIAL_FIELDS: dict[str, tuple[str, ...]] = {
    "immich": ("server_url", "api_key"),
    "nextcloud": ("base_url", "username", "password", "folder"),
}

DELIVERY_SECRET_FIELDS: dict[str, frozenset[str]] = {
    "immich": frozenset({"api_key"}),
    "nextcloud": frozenset({"password"}),
}


class CredentialStoreError(RuntimeError):
    """The operating system credential store could not complete an operation."""


def _ensure_available() -> None:
    try:
        priority = keyring.get_keyring().priority
    except (KeyringError, RuntimeError) as exc:
        raise CredentialStoreError("The system credential store is unavailable") from exc
    if priority <= 0:
        raise CredentialStoreError("The system credential store is unavailable")


def _validate_target(target: str) -> None:
    if target not in DELIVERY_CREDENTIAL_FIELDS:
        raise ValueError("Credential storage is only available for Immich and Nextcloud")


def _clean_config(target: str, config: dict[str, Any]) -> dict[str, str]:
    fields = DELIVERY_CREDENTIAL_FIELDS[target]
    return {
        field: value if field in DELIVERY_SECRET_FIELDS[target] else value.strip()
        for field in fields
        if isinstance((value := config.get(field)), str) and (value if field in DELIVERY_SECRET_FIELDS[target] else value.strip())
    }


def save_delivery_credentials(target: str, config: dict[str, Any]) -> None:
    """Store one delivery connection in the current user's system vault."""
    _validate_target(target)
    _ensure_available()
    cleaned = _clean_config(target, config)
    missing_secrets = DELIVERY_SECRET_FIELDS[target] - cleaned.keys()
    if missing_secrets:
        raise ValueError(f"Missing secret fields: {', '.join(sorted(missing_secrets))}")
    payload = json.dumps({"version": 1, "config": cleaned}, separators=(",", ":"))
    try:
        keyring.set_password(SERVICE_NAME, target, payload)
    except (KeyringError, RuntimeError) as exc:
        raise CredentialStoreError("The system credential store is unavailable") from exc


def load_delivery_credentials(target: str) -> dict[str, str] | None:
    """Load a delivery connection, returning ``None`` when none is stored."""
    _validate_target(target)
    _ensure_available()
    try:
        payload = keyring.get_password(SERVICE_NAME, target)
    except (KeyringError, RuntimeError) as exc:
        raise CredentialStoreError("The system credential store is unavailable") from exc
    if payload is None:
        return None
    try:
        decoded = json.loads(payload)
    except (TypeError, json.JSONDecodeError) as exc:
        raise CredentialStoreError("The stored delivery credential is invalid") from exc
    if not isinstance(decoded, dict) or not isinstance(decoded.get("config"), dict):
        raise CredentialStoreError("The stored delivery credential is invalid")
    return _clean_config(target, decoded["config"])


def delete_delivery_credentials(target: str) -> bool:
    """Delete a stored connection, returning whether one previously existed."""
    _validate_target(target)
    if load_delivery_credentials(target) is None:
        return False
    try:
        keyring.delete_password(SERVICE_NAME, target)
    except PasswordDeleteError as exc:
        raise CredentialStoreError("The stored delivery credential could not be removed") from exc
    except (KeyringError, RuntimeError) as exc:
        raise CredentialStoreError("The system credential store is unavailable") from exc
    return True


def public_delivery_credentials(target: str, config: dict[str, str]) -> dict[str, Any]:
    """Return saved connection metadata without exposing a secret value."""
    secret_fields = DELIVERY_SECRET_FIELDS[target]
    return {
        "target": target,
        "saved": True,
        "storage_available": True,
        **{key: value for key, value in config.items() if key not in secret_fields},
    }


# ---- AI detection API keys -----------------------------------------------------------
AI_SERVICE_NAME = "ScanSplitter AI"
AI_PROVIDERS: dict[str, str] = {"openrouter": "OPENROUTER_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
_PREFERRED = "preferred_provider"


def _validate_provider(provider: str) -> None:
    if provider not in AI_PROVIDERS:
        raise ValueError("provider must be one of: " + ", ".join(AI_PROVIDERS))


def save_ai_key(provider: str, api_key: str) -> None:
    """Store an AI provider key in the system vault and make that provider preferred."""
    _validate_provider(provider)
    api_key = api_key.strip()
    if not api_key or len(api_key) > 512 or any(c.isspace() for c in api_key):
        raise ValueError("Enter a valid API key")
    _ensure_available()
    try:
        keyring.set_password(AI_SERVICE_NAME, provider, api_key)
        keyring.set_password(AI_SERVICE_NAME, _PREFERRED, provider)
    except (KeyringError, RuntimeError) as exc:
        raise CredentialStoreError("The system credential store is unavailable") from exc


def _stored(name: str) -> str | None:
    try:
        _ensure_available()
        return keyring.get_password(AI_SERVICE_NAME, name)
    except (CredentialStoreError, KeyringError, RuntimeError):
        return None


def delete_ai_key(provider: str) -> bool:
    """Forget a stored AI key; returns whether one existed."""
    _validate_provider(provider)
    if _stored(provider) is None:
        return False
    try:
        keyring.delete_password(AI_SERVICE_NAME, provider)
    except PasswordDeleteError as exc:
        raise CredentialStoreError("The stored API key could not be removed") from exc
    except (KeyringError, RuntimeError) as exc:
        raise CredentialStoreError("The system credential store is unavailable") from exc
    return True


def ai_key(provider: str) -> tuple[str | None, str | None]:
    """(key, source) for a provider. The environment variable wins over the vault;
    source is "env", "keychain" or None. Never raises when the vault is unavailable."""
    _validate_provider(provider)
    env = os.environ.get(AI_PROVIDERS[provider], "").strip()
    if env:
        return env, "env"
    stored = (_stored(provider) or "").strip()
    return (stored, "keychain") if stored else (None, None)


def preferred_ai_provider() -> str | None:
    """Provider to use when no explicit choice is made: SCANSPLITTER_HYBRID_PROVIDER, else
    the provider whose key was saved last (if still configured), else any configured one
    (Anthropic first)."""
    explicit = os.environ.get("SCANSPLITTER_HYBRID_PROVIDER", "").strip()
    if explicit:
        return explicit
    preferred = _stored(_PREFERRED)
    if preferred in AI_PROVIDERS and ai_key(preferred)[0]:
        return preferred
    for provider in ("anthropic", "openrouter"):
        if ai_key(provider)[0]:
            return provider
    return None
