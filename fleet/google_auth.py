"""Google sign-in for the Mission Control UI.

The host supplies the OAuth client. A session cookie is a Fernet token of the
verified email. Webhooks and the intake API do not use this cookie.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.parse
import urllib.request
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers

from fleet.core import Fleet

SESSION_COOKIE = "jops_session"
STATE_COOKIE = "jops_oauth_state"
SESSION_SECONDS = 7 * 24 * 60 * 60
# The operator account. JOPS_GOOGLE_ALLOWED_EMAILS replaces this list when set.
DEFAULT_ALLOWED = ("jlapinsky1@gmail.com",)
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_CERTS = "https://www.googleapis.com/oauth2/v3/certs"
_certs: dict[str, Any] = {"fetched": 0.0, "keys": {}}


def allowed_emails() -> set[str]:
    raw = os.environ.get("JOPS_GOOGLE_ALLOWED_EMAILS", "")
    if raw.strip():
        return {part.strip().lower() for part in raw.split(",") if part.strip()}
    return {email.lower() for email in DEFAULT_ALLOWED}


def google_configured() -> bool:
    return bool(os.environ.get("JOPS_GOOGLE_CLIENT_ID") and os.environ.get("JOPS_GOOGLE_CLIENT_SECRET"))


def issue_session(fleet: Fleet, email: str) -> str:
    payload = json.dumps({"email": email.lower(), "exp": int(time.time()) + SESSION_SECONDS}).encode()
    return fleet.fernet.encrypt(payload).decode()


def read_session(fleet: Fleet, token: str | None) -> str | None:
    if not token:
        return None
    try:
        data = json.loads(fleet.fernet.decrypt(token.encode(), ttl=SESSION_SECONDS))
    except Exception:
        return None
    email = str(data.get("email") or "").strip().lower()
    if email not in allowed_emails():
        return None
    return email


def safe_next(value: str | None) -> str:
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    if value.startswith("/auth") or value.startswith("/login") or value.startswith("/api"):
        return "/"
    return value


def redirect_uri(base_url: str) -> str:
    configured = os.environ.get("JOPS_PUBLIC_URL", "").rstrip("/")
    base = configured or base_url.rstrip("/")
    return base + "/auth/google/callback"


def authorization_url(redirect: str, state: str) -> str:
    query = urllib.parse.urlencode({
        "client_id": os.environ["JOPS_GOOGLE_CLIENT_ID"],
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": "openid email",
        "state": state,
        "prompt": "select_account",
        "access_type": "online",
    })
    return f"{GOOGLE_AUTH}?{query}"


def exchange_code(code: str, redirect: str) -> str:
    body = urllib.parse.urlencode({
        "code": code,
        "client_id": os.environ["JOPS_GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["JOPS_GOOGLE_CLIENT_SECRET"],
        "redirect_uri": redirect,
        "grant_type": "authorization_code",
    }).encode()
    request = urllib.request.Request(GOOGLE_TOKEN, data=body, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode())
    token = payload.get("id_token")
    if not token:
        raise ValueError("That Google sign-in did not complete. Try again.")
    return token


def verify_id_token(token: str, jwks: dict, client_id: str, allowed: set[str], now: int | None = None) -> str:
    try:
        header_b, payload_b, sig_b = token.split(".")
        header = json.loads(_b64decode(header_b))
    except (ValueError, json.JSONDecodeError):
        raise ValueError("That Google sign-in did not complete. Try again.")
    if header.get("alg") != "RS256":
        raise ValueError("That Google sign-in did not complete. Try again.")
    key = next((item for item in jwks.get("keys") or [] if item.get("kid") == header.get("kid")), None)
    if not key:
        raise ValueError("That Google sign-in did not complete. Try again.")
    try:
        public = RSAPublicNumbers(_b64_int(key["e"]), _b64_int(key["n"])).public_key()
        public.verify(_b64decode(sig_b), f"{header_b}.{payload_b}".encode(), PKCS1v15(), hashes.SHA256())
        claims = json.loads(_b64decode(payload_b))
    except (InvalidSignature, KeyError, ValueError, json.JSONDecodeError):
        raise ValueError("That Google sign-in did not complete. Try again.")
    return accept_claims(claims, client_id, allowed, now)


def accept_claims(claims: dict, client_id: str, allowed: set[str], now: int | None = None) -> str:
    moment = int(time.time()) if now is None else now
    if claims.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
        raise ValueError("That Google account cannot open JOPS.")
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if client_id not in audiences:
        raise ValueError("That Google account cannot open JOPS.")
    if int(claims.get("exp") or 0) <= moment:
        raise ValueError("That Google sign-in expired. Try again.")
    if claims.get("email_verified") not in (True, "true"):
        raise ValueError("That Google account cannot open JOPS.")
    email = str(claims.get("email") or "").strip().lower()
    if email not in allowed:
        raise ValueError("That Google account cannot open JOPS.")
    return email


def google_certs() -> dict:
    if time.time() - float(_certs["fetched"]) < 3600 and _certs["keys"]:
        return _certs["keys"]
    with urllib.request.urlopen(GOOGLE_CERTS, timeout=15) as response:
        keys = json.loads(response.read().decode())
    _certs["fetched"] = time.time()
    _certs["keys"] = keys
    return keys


def login_page(error: str) -> str:
    notice = {
        "config": "Google sign-in is not configured on this server yet.",
        "denied": "That Google account cannot open JOPS.",
        "expired": "That Google sign-in expired. Try again.",
        "state": "Sign-in did not complete. Try again.",
    }.get(error, "")
    button = ""
    if google_configured():
        button = '<a class="go" href="/auth/google">Sign in with Google</a>'
    elif not notice:
        notice = "Google sign-in is not configured on this server yet."
    message = f'<p class="notice">{notice}</p>' if notice else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Sign in · JOPS</title>
  <style>
    body {{ margin: 0; min-height: 100vh; display: grid; place-items: center;
      background: #07080f; color: #f5f6fb; font-family: Inter, ui-sans-serif, system-ui, sans-serif; }}
    main {{ width: min(420px, calc(100% - 32px)); background: #12131d; border: 1px solid rgba(255,255,255,0.07);
      border-radius: 18px; padding: 28px; box-shadow: 0 20px 60px rgba(0,0,0,0.35); }}
    .mark {{ width: 36px; height: 36px; border-radius: 10px; display: grid; place-items: center;
      background: linear-gradient(160deg, #c4b5fd, #7c3aed); font-weight: 700; }}
    h1 {{ font-size: 22px; margin: 14px 0 6px; }}
    p {{ color: #9b9caf; line-height: 1.5; }}
    .notice {{ color: #fbbf24; }}
    .go {{ display: inline-block; margin-top: 8px; background: #6d28d9; color: white; text-decoration: none;
      border-radius: 10px; padding: 10px 14px; font-weight: 650; }}
  </style>
</head>
<body>
  <main>
    <div class="mark">J</div>
    <h1>JOPS</h1>
    <p>Sign in with the Google account that owns this console.</p>
    {message}
    {button}
  </main>
</body>
</html>
"""


def _b64decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _b64_int(data: str) -> int:
    return int.from_bytes(_b64decode(data), "big")
