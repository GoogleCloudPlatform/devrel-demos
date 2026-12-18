# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Server-side session authentication (live/).

Replaces unauthenticated ?id= params with HMAC-SHA256 signed bearer tokens.
In production on Google Cloud, pair with Identity-Aware Proxy (IAP), OAuth2/OIDC,
or Cloud Run IAM authentication (--no-allow-unauthenticated).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Mapping

ALLOWED_ROLES = frozenset({"attendee", "organizer"})


def is_production_env() -> bool:
    """Detect Cloud Run (K_SERVICE) or explicit production environment."""
    return bool(os.environ.get("K_SERVICE")) or (
        os.environ.get("ENV", "").strip().lower() in {"prod", "production"}
    )


def is_demo_endpoints_enabled() -> bool:
    """Gate local demo sign-in and reset helpers so they fail closed in prod."""
    override = os.environ.get("ALLOW_DEMO_ENDPOINTS", "").strip().lower()
    if override in {"1", "true", "yes"}:
        return True
    if override in {"0", "false", "no"}:
        return False
    return not is_production_env()


def _load_signing_secret() -> bytes:
    """Load signing secret from env (Secret Manager in prod) or generate ephemeral key."""
    configured = os.environ.get("SESSION_SIGNING_SECRET", "").strip()
    if configured:
        if len(configured) < 16 and is_production_env():
            raise RuntimeError("SESSION_SIGNING_SECRET must be at least 16 characters in production.")
        return configured.encode("utf-8")
    if is_production_env():
        raise RuntimeError(
            "SESSION_SIGNING_SECRET environment variable is required in production "
            "(mount via Google Cloud Secret Manager --set-secrets)."
        )
    # Ephemeral per-process CSPRNG key for zero-config local demos & tests
    return secrets.token_bytes(32)


_SIGNING_SECRET = _load_signing_secret()


@dataclass(frozen=True)
class Principal:
    user_id: int
    role: str  # "attendee" or "organizer"
    display_name: str


def issue_token(user_id: int, role: str, display_name: str, ttl_seconds: int = 3600) -> str:
    """Issue a signed bearer token carrying verified identity and role."""
    if role not in ALLOWED_ROLES:
        raise ValueError(f"Unsupported role: {role!r}")
    if ttl_seconds <= 0 or ttl_seconds > 86400:
        raise ValueError("ttl_seconds must be between 1 and 86400.")
    now = int(time.time())
    payload = {
        "sub": int(user_id),
        "role": role,
        "name": str(display_name),
        "iat": now,
        "exp": now + int(ttl_seconds),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_SIGNING_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_token(token: str) -> Principal | None:
    """Verify HMAC signature, claims, and expiration; return Principal or None."""
    if not token or "." not in token or len(token) > 2048:
        return None
    b64, sig = token.split(".", 1)
    if not b64 or not sig:
        return None
    expected = hmac.new(_SIGNING_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        exp = int(payload["exp"])
        user_id = int(payload["sub"])
        role = str(payload["role"])
        display_name = str(payload["name"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None

    if role not in ALLOWED_ROLES or not display_name:
        return None
    if exp < int(time.time()):
        return None
    return Principal(user_id=user_id, role=role, display_name=display_name)


def authenticate_headers(headers: Mapping[str, str]) -> Principal | None:
    """Extract and verify Bearer token from HTTP Authorization header."""
    auth = headers.get("Authorization") or headers.get("authorization") or ""
    if not auth.startswith("Bearer "):
        return None
    return verify_token(auth[7:].strip())
