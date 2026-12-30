#!/usr/bin/env python3
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""In-cluster OIDC Relying Party (`pr-gate`) for Agent Substrate Actor JWTs.

Follows the official Agent Substrate Actor JWT verification contract:
  1. Verifies `iss == EXPECTED_ISSUER` (`https://idp.ate-system.svc`).
  2. Discovers `jwks_uri` from `<issuer>/.well-known/openid-configuration` over
     HTTPS using the projected `servicedns.podcert.ate.dev/identity` CA bundle.
  3. Cryptographically verifies `ES256` (P-256) or `RS256` JWT signatures
     against the matching `kid`, rate-limiting JWKS refetches on unknown `kid`
     so zero-downtime key rotation works without exposing a DoS vector.
  4. Validates `aud` contains `EXPECTED_AUDIENCE`, checks `exp` / `nbf`, and
     requires `sub.startswith("actor/")` (rejecting `worker-for-actor/*`).
"""

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
import threading
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils

PORT = int(os.environ.get("PORT", "8080"))
EXPECTED_ISSUER = os.environ.get("EXPECTED_ISSUER", "https://idp.ate-system.svc").rstrip("/")
EXPECTED_AUDIENCE = os.environ.get("EXPECTED_AUDIENCE", "https://pr-gate.coding-fleet.svc")
CA_BUNDLE_PATH = os.environ.get("ATE_CA_BUNDLE", "/var/run/ate/ca.crt")
JWKS_CACHE_TTL_SECONDS = float(os.environ.get("JWKS_CACHE_TTL_SECONDS", "300"))
JWKS_REFETCH_MIN_INTERVAL = float(os.environ.get("JWKS_REFETCH_MIN_INTERVAL", "5"))
CLOCK_SKEW_SECONDS = 30


def b64url_decode(segment: str) -> bytes:
  pad = "=" * ((4 - len(segment) % 4) % 4)
  return base64.urlsafe_b64decode(segment + pad)


def jwk_to_public_key(jwk: Dict[str, Any]):
  kty = str(jwk.get("kty", "")).upper()
  if kty == "EC":
    crv = str(jwk.get("crv", ""))
    if crv != "P-256":
      raise ValueError(f"Unsupported EC curve: {crv}")
    x = int.from_bytes(b64url_decode(str(jwk["x"])), "big")
    y = int.from_bytes(b64url_decode(str(jwk["y"])), "big")
    return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
  if kty == "RSA":
    n = int.from_bytes(b64url_decode(str(jwk["n"])), "big")
    e = int.from_bytes(b64url_decode(str(jwk["e"])), "big")
    return rsa.RSAPublicNumbers(e, n).public_key()
  raise ValueError(f"Unsupported JWK kty: {kty}")


def verify_jws_signature(alg: str, pubkey, signing_input: bytes, raw_sig: bytes) -> None:
  if alg == "ES256":
    if len(raw_sig) != 64:
      raise InvalidSignature("ES256 raw signature must be 64 bytes (r || s)")
    r = int.from_bytes(raw_sig[:32], "big")
    s = int.from_bytes(raw_sig[32:], "big")
    der_sig = utils.encode_dss_signature(r, s)
    pubkey.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
    return
  if alg == "RS256":
    pubkey.verify(raw_sig, signing_input, padding.PKCS1v15(), hashes.SHA256())
    return
  raise ValueError(f"Unsupported JWT alg: {alg}")


class ActorJwtVerifier:
  """OIDC JWKS fetcher + cryptographic Actor JWT verifier."""

  def __init__(
      self,
      expected_issuer: str,
      expected_audience: str,
      ca_bundle_path: Optional[str] = None,
      jwks_fetcher: Optional[Callable[[], Dict[str, Any]]] = None,
      cache_ttl: float = JWKS_CACHE_TTL_SECONDS,
      min_refetch_interval: float = JWKS_REFETCH_MIN_INTERVAL,
  ):
    self.expected_issuer = expected_issuer.rstrip("/")
    self.expected_audience = expected_audience
    self.ca_bundle_path = ca_bundle_path
    self._jwks_fetcher = jwks_fetcher or self._fetch_jwks_from_oidc
    self._cache_ttl = cache_ttl
    self._min_refetch = min_refetch_interval
    self._lock = threading.Lock()
    self._keys_by_kid: Dict[str, Dict[str, Any]] = {}
    self._last_fetch: float = 0.0

  def _fetch_jwks_from_oidc(self) -> Dict[str, Any]:
    ctx = (
        ssl.create_default_context(cafile=self.ca_bundle_path)
        if self.ca_bundle_path and Path(self.ca_bundle_path).is_file()
        else ssl.create_default_context()
    )
    disc_url = f"{self.expected_issuer}/.well-known/openid-configuration"
    with urllib.request.urlopen(disc_url, timeout=10.0, context=ctx) as resp:
      disc = json.loads(resp.read().decode("utf-8"))
    if str(disc.get("issuer", "")).rstrip("/") != self.expected_issuer:
      raise ValueError(
          f"OIDC discovery issuer mismatch: expected {self.expected_issuer}, got {disc.get('issuer')}"
      )
    jwks_uri = str(disc["jwks_uri"])
    with urllib.request.urlopen(jwks_uri, timeout=10.0, context=ctx) as resp:
      return json.loads(resp.read().decode("utf-8"))

  def refresh_jwks(self, force: bool = False) -> List[str]:
    now = time.monotonic()
    with self._lock:
      if not force and self._keys_by_kid and (now - self._last_fetch) < self._cache_ttl:
        return sorted(self._keys_by_kid.keys())
      if force and self._last_fetch and (now - self._last_fetch) < self._min_refetch:
        return sorted(self._keys_by_kid.keys())
    doc = self._jwks_fetcher()
    keys: Dict[str, Dict[str, Any]] = {}
    for entry in doc.get("keys") or []:
      if isinstance(entry, dict) and entry.get("kid"):
        keys[str(entry["kid"])] = entry
    with self._lock:
      self._keys_by_kid = keys
      self._last_fetch = time.monotonic()
      return sorted(self._keys_by_kid.keys())

  def cached_kids(self) -> List[str]:
    with self._lock:
      return sorted(self._keys_by_kid.keys())

  def _get_jwk(self, kid: str) -> Optional[Dict[str, Any]]:
    with self._lock:
      entry = self._keys_by_kid.get(kid)
      expired = (time.monotonic() - self._last_fetch) >= self._cache_ttl
    if entry is not None and not expired:
      return entry
    # Unknown kid or stale cache -> rate-limited refetch from ate-idp-server.
    self.refresh_jwks(force=(entry is None))
    with self._lock:
      return self._keys_by_kid.get(kid)

  def verify(self, token: str, now_ts: Optional[float] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    parts = token.split(".")
    if len(parts) != 3:
      raise ValueError("JWT must have 3 dot-separated segments")
    header = json.loads(b64url_decode(parts[0]).decode("utf-8"))
    claims = json.loads(b64url_decode(parts[1]).decode("utf-8"))
    raw_sig = b64url_decode(parts[2])

    alg = str(header.get("alg", ""))
    kid = str(header.get("kid", ""))
    if alg not in ("ES256", "RS256"):
      raise ValueError(f"Unsupported or disallowed JWT alg `{alg}`")
    if not kid:
      raise ValueError("JWT header missing `kid`")

    # 1. Issuer check before hitting JWKS
    iss = str(claims.get("iss", "")).rstrip("/")
    if iss != self.expected_issuer:
      raise ValueError(f"Untrusted issuer `{iss}` (expected `{self.expected_issuer}`)")

    # 2. Fetch matching public key & verify cryptographic signature
    jwk = self._get_jwk(kid)
    if jwk is None:
      raise ValueError(f"Unknown signing key id `{kid}` in JWKS")
    if jwk.get("alg") and str(jwk["alg"]) != alg:
      raise ValueError(f"JWT alg `{alg}` does not match JWK alg `{jwk['alg']}`")
    pubkey = jwk_to_public_key(jwk)
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    try:
      verify_jws_signature(alg, pubkey, signing_input, raw_sig)
    except InvalidSignature as exc:
      raise ValueError(f"Invalid JWT signature for kid `{kid}`") from exc

    # 3. Audience check
    aud = claims.get("aud")
    aud_list = aud if isinstance(aud, list) else ([aud] if isinstance(aud, str) else [])
    if self.expected_audience not in aud_list:
      raise ValueError(f"Audience `{self.expected_audience}` missing from aud={aud_list}")

    # 4. Expiration & Not-Before checks
    now = time.time() if now_ts is None else now_ts
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or now > float(exp) + CLOCK_SKEW_SECONDS:
      raise ValueError("JWT is expired")
    nbf = claims.get("nbf")
    if isinstance(nbf, (int, float)) and now + CLOCK_SKEW_SECONDS < float(nbf):
      raise ValueError("JWT is not yet valid (nbf)")

    # 5. Subject prefix check: reject `worker-for-actor/*` impersonation!
    sub = str(claims.get("sub", ""))
    if not sub.startswith("actor/"):
      raise ValueError(f"Subject `{sub}` must start with `actor/` (worker-for-actor tokens rejected)")

    return header, claims


class SubmissionStore:
  """Thread-safe in-memory ledger of cryptographically verified PR submissions."""

  def __init__(self, max_entries: int = 100):
    self._lock = threading.Lock()
    self._entries: List[Dict[str, Any]] = []
    self._rejected: int = 0
    self._max = max_entries

  def record_accepted(self, entry: Dict[str, Any]) -> Dict[str, Any]:
    with self._lock:
      entry = dict(entry)
      entry["id"] = len(self._entries) + 1
      self._entries.append(entry)
      if len(self._entries) > self._max:
        self._entries = self._entries[-self._max:]
      return entry

  def record_rejected(self) -> None:
    with self._lock:
      self._rejected += 1

  def snapshot(self, kids: List[str]) -> Dict[str, Any]:
    with self._lock:
      return {
          "expected_issuer": EXPECTED_ISSUER,
          "expected_audience": EXPECTED_AUDIENCE,
          "cached_jwks_kids": kids,
          "accepted_count": len(self._entries),
          "rejected_count": self._rejected,
          "submissions": list(reversed(self._entries)),
      }


def make_handler(verifier: ActorJwtVerifier, store: SubmissionStore):
  class PrGateHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
      del fmt, args

    def _send_json(self, code: int, doc: Dict[str, Any]) -> None:
      data = json.dumps(doc, indent=2).encode("utf-8")
      self.send_response(code)
      self.send_header("Content-Type", "application/json")
      self.send_header("Content-Length", str(len(data)))
      self.end_headers()
      self.wfile.write(data)

    def do_GET(self):
      path_only = self.path.split("?", 1)[0]
      if path_only == "/healthz":
        self._send_json(200, {"status": "ok", "cached_kids": verifier.cached_kids()})
        return
      if path_only == "/submissions":
        self._send_json(200, store.snapshot(verifier.cached_kids()))
        return
      self._send_json(404, {"error": "not found"})

    def do_POST(self):
      path_only = self.path.split("?", 1)[0]
      if path_only != "/submit":
        self._send_json(404, {"error": "not found"})
        return

      auth = self.headers.get("Authorization", "")
      if not auth.startswith("Bearer "):
        store.record_rejected()
        self._send_json(401, {"accepted": False, "error": "Missing Authorization: Bearer <Actor JWT>"})
        return
      token = auth.split(" ", 1)[1].strip()
      try:
        header, claims = verifier.verify(token)
      except Exception as exc:
        store.record_rejected()
        self._send_json(401, {"accepted": False, "error": f"Actor JWT verification failed: {exc}"})
        return

      length = int(self.headers.get("Content-Length", "0"))
      raw = self.rfile.read(length) if length > 0 else b"{}"
      try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(payload, dict):
          payload = {}
      except json.JSONDecodeError:
        payload = {}

      actor_meta = claims.get("actor.ate.dev") if isinstance(claims.get("actor.ate.dev"), dict) else {}
      sub = str(claims["sub"])
      record = store.record_accepted({
          "actor_sub": sub,
          "atespace": actor_meta.get("atespace"),
          "actor_name": actor_meta.get("actorName") or sub.split("/")[-1],
          "actor_uid": actor_meta.get("actorUID"),
          "kid": header["kid"],
          "alg": header["alg"],
          "ticket": str(payload.get("ticket", "UNKNOWN"))[:32],
          "patch_sha": str(payload.get("patch_sha", ""))[:32],
          "patch_bytes": int(payload.get("patch_bytes", 0) or 0),
          "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
      })
      self._send_json(200, {
          "accepted": True,
          "submission_id": record["id"],
          "pr_sub": record["actor_sub"],
          "jwt_kid": record["kid"],
          "alg": record["alg"],
          "actor_uid": record["actor_uid"],
          "ticket": record["ticket"],
          "patch_sha": record["patch_sha"],
      })

  return PrGateHandler


def main() -> None:
  verifier = ActorJwtVerifier(
      expected_issuer=EXPECTED_ISSUER,
      expected_audience=EXPECTED_AUDIENCE,
      ca_bundle_path=CA_BUNDLE_PATH,
  )
  # Warm JWKS cache on startup (non-fatal if idp is still rolling out)
  try:
    kids = verifier.refresh_jwks(force=True)
    print(json.dumps({"event": "jwks_warmed", "kids": kids}), flush=True)
  except Exception as exc:
    print(json.dumps({"event": "jwks_warm_deferred", "error": str(exc)}), flush=True)

  store = SubmissionStore()
  server = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(verifier, store))
  print(
      json.dumps({
          "event": "pr_gate_started",
          "port": PORT,
          "issuer": EXPECTED_ISSUER,
          "audience": EXPECTED_AUDIENCE,
      }),
      flush=True,
  )
  try:
    server.serve_forever()
  finally:
    server.server_close()


if __name__ == "__main__":
  main()
