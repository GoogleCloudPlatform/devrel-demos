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

"""Google Cloud auth helpers, Cloud Run OIDC token client, and fail-closed IdentityVerifier.

Handles:
- Container-native ADC access tokens via google-auth (never shells out to gcloud in Cloud Run).
- Cloud Run metadata server ID tokens for service-to-service IAM calls (including Agent Identity).
- Fail-closed caller identity verification supporting standard OIDC JWTs and Cloud Run Agent
  Identity SPIFFE workload JWTs pre-verified by Google Front End (--no-allow-unauthenticated).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import threading
import time
from typing import Any, Callable, Mapping, Sequence

import google.auth
from google.auth.transport import requests as google_requests
import httpx

__all__ = [
    "CallerIdentity",
    "IdentityError",
    "IdentityVerifier",
    "TokenVerifier",
    "build_service_auth_headers",
    "fetch_oidc_id_token",
    "get_access_token",
]

TokenVerifier = Callable[[str, str], Mapping[str, Any]]

METADATA_IDENTITY_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
)
METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)

_ACCESS_LOCK = threading.Lock()
_ADC_CREDENTIALS = None
_ADC_REQUEST = google_requests.Request()

_OIDC_LOCK = threading.Lock()
_OIDC_CACHE: dict[str, tuple[str, float]] = {}


class IdentityError(Exception):
    """Raised when caller authentication or authorization fails."""

    def __init__(self, status_code: int, reason_code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.reason_code = reason_code
        self.detail = detail


@dataclass(frozen=True)
class CallerIdentity:
    """Verified caller principal metadata."""

    principal: str
    auth_mode: str
    claims: dict[str, Any]


def get_access_token() -> str:
    """Fetch a fresh OAuth2 access token using ADC (works on Cloud Run, Agent Identity, and local dev)."""
    global _ADC_CREDENTIALS
    with _ACCESS_LOCK:
        if _ADC_CREDENTIALS is None:
            _ADC_CREDENTIALS, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
        if not _ADC_CREDENTIALS.valid or not _ADC_CREDENTIALS.token:
            _ADC_CREDENTIALS.refresh(_ADC_REQUEST)
        token = str(_ADC_CREDENTIALS.token or "").strip()
        if not token:
            raise RuntimeError("ADC credentials returned an empty access token.")
        return token


def _jwt_expiry(token: str) -> float:
    try:
        parts = token.split(".")
        if len(parts) == 3:
            padded = parts[1] + "=" * (-len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
            exp = float(claims.get("exp", 0))
            if exp > time.time():
                return exp
    except Exception:
        pass
    return time.time() + 300.0


def fetch_oidc_id_token(audience: str, timeout: float = 3.0) -> str:
    """Fetch a Cloud Run / GCE metadata OIDC ID token for target audience (cached until expiry)."""
    clean_aud = audience.strip().rstrip("/")
    now = time.time()
    with _OIDC_LOCK:
        cached = _OIDC_CACHE.get(clean_aud)
        if cached and now < cached[1] - 60.0:
            return cached[0]

    resp = httpx.get(
        METADATA_IDENTITY_URL,
        params={"audience": clean_aud, "format": "full"},
        headers={"Metadata-Flavor": "Google"},
        timeout=timeout,
    )
    resp.raise_for_status()
    token = resp.text.strip()
    if not token:
        raise RuntimeError("Metadata server returned empty OIDC identity token.")
    with _OIDC_LOCK:
        _OIDC_CACHE[clean_aud] = (token, _jwt_expiry(token))
    return token


def build_service_auth_headers(
    target_url: str,
    auth_mode: str,
    local_principal: str = "local-caller",
    traceparent: str | None = None,
) -> dict[str, str]:
    """Build outbound headers for service-to-service HTTP calls in Cloud Run OIDC or local mode."""
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if traceparent:
        headers["traceparent"] = traceparent
    if auth_mode.strip().lower() == "oidc":
        aud = target_url.strip().rstrip("/")
        headers["Authorization"] = f"Bearer {fetch_oidc_id_token(aud)}"
    else:
        headers["X-Demo-Principal"] = local_principal
    return headers


def _get_header(headers: Mapping[str, str], name: str) -> str:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value.strip()
    return ""


def _parse_allowed_principals(raw: Sequence[str] | str | None) -> frozenset[str]:
    if raw is None:
        return frozenset()
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in raw if str(part).strip()]
    if not items or "*" in items:
        return frozenset()
    return frozenset(items)


def _decode_gfe_verified_jwt_claims(token: str, expected_audience: str) -> dict[str, Any] | None:
    """Decode JWT payload ONLY when Cloud Run IAM already validated the token signature at GFE."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None

    iss = str(payload.get("iss") or "").strip()
    trusted_iss = (
        iss in {"https://accounts.google.com", "accounts.google.com"}
        or iss.startswith("https://iam.googleapis.com/")
        or iss.startswith("https://agents.global.")
        or iss.startswith("https://sts.googleapis.com")
    )
    if not trusted_iss:
        return None

    aud = payload.get("aud")
    if expected_audience:
        clean_expected = expected_audience.rstrip("/")
        if isinstance(aud, list):
            if not any(str(a).rstrip("/") == clean_expected for a in aud):
                return None
        elif str(aud or "").strip().rstrip("/") != clean_expected:
            return None
    return payload


def _verify_google_oidc_token(token: str, audience: str) -> Mapping[str, Any]:
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(token, _ADC_REQUEST, audience=audience)


class IdentityVerifier:
    """Fail-closed caller identity verifier supporting local and Cloud Run OIDC/Agent Identity."""

    def __init__(
        self,
        *,
        auth_mode: str = "local",
        oidc_audience: str = "",
        allowed_principals: Sequence[str] | str = "",
        trust_cloud_run_iam: bool = False,
        token_verifier: TokenVerifier | None = None,
    ) -> None:
        mode = auth_mode.strip().lower()
        if mode not in {"local", "oidc"}:
            raise ValueError(f"Unsupported AUTH_MODE: {auth_mode!r}")
        self.auth_mode = mode
        self.oidc_audience = oidc_audience.strip().rstrip("/")
        self.allowed_principals = _parse_allowed_principals(allowed_principals)
        self.trust_cloud_run_iam = trust_cloud_run_iam
        self._token_verifier = token_verifier or _verify_google_oidc_token

    def verify(
        self,
        headers: Mapping[str, str],
        allowed_override: Sequence[str] | str | None = None,
        require_allowlist_in_oidc: bool = False,
    ) -> CallerIdentity:
        allowed = (
            _parse_allowed_principals(allowed_override)
            if allowed_override is not None
            else self.allowed_principals
        )
        if self.auth_mode == "local":
            return self._verify_local(headers, allowed)
        return self._verify_oidc(headers, allowed, require_allowlist=require_allowlist_in_oidc)

    def _verify_local(self, headers: Mapping[str, str], allowed: frozenset[str]) -> CallerIdentity:
        principal = _get_header(headers, "x-demo-principal") or "local-agent"
        if allowed and principal not in allowed:
            raise IdentityError(
                403,
                "UNAUTHORIZED_PRINCIPAL",
                f"Principal '{principal}' is not authorized.",
            )
        return CallerIdentity(principal=principal, auth_mode="local", claims={})

    def _verify_oidc(
        self,
        headers: Mapping[str, str],
        allowed: frozenset[str],
        *,
        require_allowlist: bool = False,
    ) -> CallerIdentity:
        auth_header = _get_header(headers, "authorization")
        if auth_header:
            parts = auth_header.split(None, 1)
            if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
                raise IdentityError(
                    401,
                    "INVALID_AUTH_HEADER",
                    "Authorization header must use 'Bearer <token>' format.",
                )
            if not self.oidc_audience:
                raise IdentityError(
                    401,
                    "OIDC_NOT_CONFIGURED",
                    "COMMAND_Z_OIDC_AUDIENCE must be configured in oidc mode.",
                )
            token = parts[1].strip()
            try:
                claims = dict(self._token_verifier(token, self.oidc_audience))
            except Exception as exc:
                # Agent Identity on Cloud Run mints SPIFFE workload JWTs verified at the Cloud Run
                # IAM edge perimeter (--no-allow-unauthenticated). Only enable TRUST_CLOUD_RUN_IAM=true
                # on services deployed with --no-allow-unauthenticated; never enable it on public services.
                fallback_claims = (
                    _decode_gfe_verified_jwt_claims(token, self.oidc_audience)
                    if self.trust_cloud_run_iam
                    else None
                )
                if fallback_claims is None:
                    raise IdentityError(
                        401,
                        "INVALID_OIDC_TOKEN",
                        f"OIDC token verification failed: {exc}",
                    ) from exc
                claims = dict(fallback_claims)
                claims["cloud_run_iam_verified"] = True

            spiffe = str(claims.get("spiffe_id") or "").strip()
            email = str(claims.get("email") or "").strip()
            sub = str(claims.get("sub") or "").strip()
            principal = spiffe or email or sub
            if not principal:
                raise IdentityError(
                    401,
                    "MISSING_PRINCIPAL_CLAIM",
                    "Verified OIDC token missing principal claim (spiffe_id/email/sub).",
                )

            if require_allowlist and not allowed:
                raise IdentityError(
                    403,
                    "ALLOWLIST_NOT_CONFIGURED",
                    "Explicit caller allowlist is required in oidc mode.",
                )
            if allowed:
                candidates = {c for c in (principal, spiffe, email, sub) if c}
                # Support matching both spiffe://... and principal://... forms cleanly.
                expanded = set(candidates)
                for c in candidates:
                    if c.startswith("spiffe://"):
                        expanded.add("principal://" + c[len("spiffe://") :])
                    elif c.startswith("principal://"):
                        expanded.add("spiffe://" + c[len("principal://") :])
                if not (expanded & allowed):
                    raise IdentityError(
                        403,
                        "UNAUTHORIZED_PRINCIPAL",
                        f"Verified principal '{principal}' is not authorized.",
                    )
            return CallerIdentity(principal=principal, auth_mode="oidc", claims=claims)

        # Fail closed when Authorization Bearer header is missing. Never trust raw
        # caller-supplied headers such as X-Spiffe-Id in OIDC mode.
        raise IdentityError(
            401,
            "MISSING_AUTH_TOKEN",
            "Missing Authorization Bearer OIDC token.",
        )
