"""User variables, encrypted the way AI QRT encrypts Settings → Variables.

Each value is a Fernet token (AES-128-CBC + HMAC-SHA256) in the secret store.
The plaintext is decrypted only when a QA run or a skill script is built, and it
is never written into the JOPS process environment. The Fernet key is derived
from JOPS_BOOTSTRAP_KEY, which the host injects. There is no encryption key file.
"""

from __future__ import annotations

import os
import re

from fleet.core import Fleet

KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

# These unlock every other secret. They are never handed to a skill or to QA.
INJECT_DENY = frozenset({
    "JOPS_BOOTSTRAP_KEY",
    "JOPS_INTAKE_TOKEN",
    "JOPS_GOOGLE_CLIENT_ID",
    "JOPS_GOOGLE_CLIENT_SECRET",
    "ENV_VAR_ENCRYPTION_KEY",
})
PLATFORM_SECRET_NAMES = frozenset({
    "intake_token",
    "github_token",
    "netlify_token",
    "render_token",
    "render_service",
    "deploy_key",
    "GITHUB_TOKEN",
    "NETLIFY_TOKEN",
    "RENDER_TOKEN",
    "RENDER_SERVICE",
    "JARVIS_RENDER_SERVICE",
    "JARVIS_WORKER_SERVICE",
    "SLACK_BOT_TOKEN",
    "SLACK_USER_TOKEN",
})


def platform_secret(fleet: Fleet, name: str) -> str | None:
    """A platform credential. Settings stores the uppercase name. Older rows use lowercase."""
    for candidate in (name.upper(), name):
        value = fleet.get_secret(candidate)
        if value:
            return value
    return None


def upsert_variable(fleet: Fleet, key: str, value: str) -> dict:
    if key in INJECT_DENY or not KEY_RE.match(key):
        raise ValueError(
            "Key must be UPPER_SNAKE_CASE: an uppercase letter, then uppercase letters, digits, and underscores."
        )
    if key in _PROTECTED_SECRETS and fleet.get_secret(key):
        raise ValueError(f"{key} is locked and cannot be changed through the console.")
    if not value.strip():
        raise ValueError("Value must not be empty.")
    conflict = key in os.environ
    fleet.put_secret(key, value)
    return {"key": key, "conflict_warning": conflict}


_PROTECTED_SECRETS = frozenset({"JOPS_TOTP_SECRET", "JOPS_TOTP_ENROLLED"})


def delete_variable(fleet: Fleet, key: str) -> None:
    if not KEY_RE.match(key):
        raise ValueError("Only a Settings variable can be deleted here.")
    if key in _PROTECTED_SECRETS:
        raise ValueError(f"{key} cannot be deleted through the console.")
    fleet.delete_secret(key)


def user_variables(fleet: Fleet) -> dict[str, str]:
    """Every Settings variable. Platform tokens and the bootstrap key stay out."""
    granted: dict[str, str] = {}
    for name in fleet.secret_names():
        if name in INJECT_DENY or name in PLATFORM_SECRET_NAMES or not KEY_RE.match(name):
            continue
        value = fleet.get_secret(name)
        if value:
            granted[name] = value
    return granted


def redact(text: str, values: list[str]) -> str:
    cleaned = text
    for value in sorted((item for item in values if item), key=len, reverse=True):
        cleaned = cleaned.replace(value, "[redacted]")
    return cleaned
