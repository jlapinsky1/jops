"""TOTP two-factor authentication for JOPS.

Wraps pyotp (RFC 6238). Compatible with Google Authenticator, Authy, 1Password.
The TOTP secret is stored encrypted in the JOPS secret store as JOPS_TOTP_SECRET.
"""

from __future__ import annotations

import pyotp

ISSUER = "JOPS"
# Track the last accepted counter to prevent replay within the valid window.
_last_accepted: dict[str, int] = {}


def generate_secret() -> str:
    """Generate a random base32-encoded secret (160 bits / 20 bytes)."""
    return pyotp.random_base32(32)


def verify(secret: str, code: str) -> bool:
    """Verify a TOTP code with ±1 window for clock skew and replay protection."""
    if not code or not code.isdigit() or len(code) != 6:
        return False
    totp = pyotp.TOTP(secret)
    if not totp.verify(code, valid_window=1):
        return False
    # Replay protection: reject if this counter was already used for this secret.
    import time
    counter = int(time.time()) // 30
    last = _last_accepted.get(secret)
    if last is not None and counter <= last:
        return False
    _last_accepted[secret] = counter
    return True


def provisioning_uri(secret: str, email: str) -> str:
    """otpauth:// URI for QR code scanning."""
    totp = pyotp.TOTP(secret)
    return totp.provisioning_uri(name=email, issuer_name=ISSUER)
