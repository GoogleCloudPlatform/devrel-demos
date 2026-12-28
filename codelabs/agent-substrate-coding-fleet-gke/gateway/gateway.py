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

"""In-cluster SPIFFE mTLS fleet-gateway + Live Coding Fleet Visualizer.

Routes `/actors/<actor>/<allowed_path>` over SPIFFE mTLS (`ate-target-actor`)
to `https://atenet-router.ate-system.svc:443`, proxies verified PR submissions
from `pr-gate`, enforces synchronous suspend (`--mode=sync`) whenever an Actor
reports `eviction_pending: true`, exposes strictly bounded Prometheus `/metrics`,
and serves the Live Coding Fleet & PR-Gate Visualizer at `/`.
"""

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import threading
import time
import urllib.request
from typing import Any, Dict, Optional, Tuple

ATESPACE = os.environ.get("ATESPACE", "coding-fleet")
ROUTER_HOST = os.environ.get("ROUTER_HOST", "atenet-router.ate-system.svc")
ROUTER_PORT = int(os.environ.get("ROUTER_PORT", "443"))
PR_GATE_URL = os.environ.get(
    "PR_GATE_URL", "http://pr-gate.coding-fleet.svc.cluster.local:8080"
).rstrip("/")
API_ENDPOINT = os.environ.get("ATE_API_ENDPOINT", "api.ate-system.svc:443")
CA_BUNDLE_PATH = os.environ.get("ATE_CA_BUNDLE", "/var/run/ate/ca.crt")
CERT_BUNDLE_PATH = os.environ.get("ATE_CERT_BUNDLE", "/var/run/ate/credential-bundle.pem")
TOKEN_PATH = os.environ.get("ATE_TOKEN_PATH", "/var/run/ate/token")
KUBECTL_ATE_BIN = os.environ.get("KUBECTL_ATE_BIN", "kubectl-ate")

IDLE_AFTER_SECONDS = float(os.environ.get("IDLE_AFTER_SECONDS", "0"))  # 0 = manual/eviction suspend only
SUSPEND_MODE = os.environ.get("SUSPEND_MODE", "async").strip().lower()
if SUSPEND_MODE not in ("sync", "async"):
  SUSPEND_MODE = "async"
REAP_INTERVAL_SECONDS = float(os.environ.get("REAP_INTERVAL_SECONDS", "0.5"))
UPSTREAM_TIMEOUT_SECONDS = float(os.environ.get("UPSTREAM_TIMEOUT_SECONDS", "60.0"))
PORT = int(os.environ.get("PORT", "8080"))
DASHBOARD_HTML_PATH = Path(__file__).resolve().parent / "dashboard.html"
MAX_TRACKED_UI_ACTORS = 32

ACTOR_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# Static allowlist prevents SSRF path traversal to arbitrary upstream routes.
ALLOWED_ACTOR_PATHS = (
    "/readyz",
    "/state",
    "/solve",
    "/oom-test",
    "/submit-pr",
    "/upload-gcs",
)
DEFAULT_FLEET_ACTORS = (
    "coder-inc-201",
    "coder-inc-202",
    "coder-inc-203",
    "gvisor-smoke",
)


class SSLContextReloader:
  """Reloads projected podCertificate & clusterTrustBundle on kubelet rotation."""

  def __init__(self, ca_path: str, cert_path: str):
    self._ca_path = Path(ca_path)
    self._cert_path = Path(cert_path)
    self._lock = threading.Lock()
    self._ctx: Optional[ssl.SSLContext] = None
    self._mtimes: Tuple[float, float] = (0.0, 0.0)

  def get_context(self) -> ssl.SSLContext:
    ca_mtime = self._ca_path.stat().st_mtime
    cert_mtime = self._cert_path.stat().st_mtime
    with self._lock:
      if self._ctx is None or (ca_mtime, cert_mtime) != self._mtimes:
        ctx = ssl.create_default_context(cafile=str(self._ca_path))
        ctx.load_cert_chain(certfile=str(self._cert_path), keyfile=str(self._cert_path))
        self._ctx = ctx
        self._mtimes = (ca_mtime, cert_mtime)
      return self._ctx


class FleetGatewayState:
  """Thread-safe fleet state tracker, eviction suspender, and bounded metrics."""

  def __init__(
      self,
      atespace: str,
      idle_after: float = 0.0,
      suspend_mode: str = "async",
      suspend_fn=None,
  ):
    self.atespace = atespace
    self.idle_after = idle_after
    self.suspend_mode = suspend_mode
    self._suspend_fn = suspend_fn or self._default_suspend
    self._lock = threading.Lock()
    self._actors: Dict[str, Dict[str, Any]] = {}
    self._suspending: set[str] = set()
    self._pool = ThreadPoolExecutor(max_workers=8)

    # Strictly bounded Prometheus counters (NEVER keyed by actor name or kid!).
    self.req_counts: Dict[str, int] = {"2xx": 0, "403": 0, "503": 0, "other_error": 0}
    self.suspend_counts: Dict[Tuple[str, str, str], int] = {}
    self.oom_isolated_total: int = 0
    self.gcs_counts: Dict[str, int] = {"200": 0, "403": 0, "other": 0}

    for name in DEFAULT_FLEET_ACTORS:
      self._ensure_actor_locked(name)

  def _ensure_actor_locked(self, actor: str) -> Dict[str, Any]:
    return self._actors.setdefault(
        actor,
        {
            "name": actor,
            "in_flight": 0,
            "last_done": 0.0,
            "needs_suspend": False,
            "last_status": None,
            "last_latency_ms": None,
            "hits": 0,
            "runtime_hint": "gvisor" if "gvisor" in actor else "microvm",
            "kernel_release": None,
            "boot_id": None,
            "eviction_pending": False,
            "ticket": None,
            "module": None,
            "tests_passed": None,
            "oom_isolated": None,
            "pr_sub": None,
            "jwt_kid": None,
            "gcs_status": None,
        },
    )

  def record_request_start(self, actor: str) -> None:
    with self._lock:
      st = self._ensure_actor_locked(actor)
      st["in_flight"] += 1
      st["needs_suspend"] = False

  def record_request_end(
      self,
      actor: str,
      target_path: str,
      status: int,
      doc: Optional[Dict[str, Any]] = None,
      latency_ms: Optional[float] = None,
  ) -> None:
    now = time.monotonic()
    eviction_pending = False
    with self._lock:
      if 200 <= status < 300:
        self.req_counts["2xx"] += 1
      elif status == 403:
        self.req_counts["403"] += 1
      elif status == 503:
        self.req_counts["503"] += 1
      else:
        self.req_counts["other_error"] += 1

      st = self._ensure_actor_locked(actor)
      st["in_flight"] = max(0, st["in_flight"] - 1)
      st["last_done"] = now
      st["last_status"] = status
      st["hits"] = int(st.get("hits", 0)) + 1
      if latency_ms is not None:
        st["last_latency_ms"] = round(latency_ms, 1)
      if self.idle_after > 0 and status != 503:
        st["needs_suspend"] = True

      if isinstance(doc, dict):
        # FastAPI HTTPException nests details under `detail`.
        inner = doc.get("detail") if isinstance(doc.get("detail"), dict) else doc
        if isinstance(inner, dict):
          if inner.get("runtime_hint"):
            st["runtime_hint"] = str(inner["runtime_hint"])
          if inner.get("kernel_release"):
            st["kernel_release"] = str(inner["kernel_release"])
          if inner.get("boot_id"):
            st["boot_id"] = str(inner["boot_id"])
          if "eviction_pending" in inner:
            st["eviction_pending"] = bool(inner["eviction_pending"])
            eviction_pending = st["eviction_pending"]
          if inner.get("ticket"):
            st["ticket"] = str(inner["ticket"])
          if inner.get("module"):
            st["module"] = str(inner["module"])
          if "tests_passed" in inner:
            st["tests_passed"] = bool(inner["tests_passed"])
          if "oom_isolated" in inner:
            st["oom_isolated"] = bool(inner["oom_isolated"])
            if inner["oom_isolated"]:
              self.oom_isolated_total += 1
          if inner.get("pr_sub"):
            st["pr_sub"] = str(inner["pr_sub"])
          if inner.get("jwt_kid"):
            st["jwt_kid"] = str(inner["jwt_kid"])
          if inner.get("gcs_status") is not None:
            gs = int(inner["gcs_status"])
            st["gcs_status"] = gs
            if 200 <= gs < 300:
              self.gcs_counts["200"] += 1
            elif gs == 403:
              self.gcs_counts["403"] += 1
            else:
              self.gcs_counts["other"] += 1
          # Hydrate nested state fields from GET /state responses.
          if target_path == "/state":
            oom_d = inner.get("last_oom_test")
            if isinstance(oom_d, dict) and "oom_isolated" in oom_d:
              st["oom_isolated"] = bool(oom_d["oom_isolated"])
            pr_d = inner.get("last_pr_submission")
            if isinstance(pr_d, dict):
              if pr_d.get("pr_sub"):
                st["pr_sub"] = str(pr_d["pr_sub"])
              if pr_d.get("jwt_kid"):
                st["jwt_kid"] = str(pr_d["jwt_kid"])
            gcs_d = inner.get("last_gcs_upload")
            if isinstance(gcs_d, dict) and gcs_d.get("gcs_status") is not None:
              st["gcs_status"] = int(gcs_d["gcs_status"])

    if eviction_pending:
      # Hard eviction contract: always --mode=sync on SIGTERM!
      self.trigger_suspend(actor, mode="sync", reason="eviction_pending")

  def trigger_suspend(self, actor: str, mode: str, reason: str) -> None:
    with self._lock:
      if actor in self._suspending:
        return
      st = self._actors.get(actor)
      if st and st["in_flight"] > 0 and reason != "eviction_pending":
        return
      self._suspending.add(actor)
      if st:
        st["needs_suspend"] = False
    self._pool.submit(self._run_suspend, actor, mode, reason)

  def _run_suspend(self, actor: str, mode: str, reason: str) -> None:
    ok = False
    try:
      ok = bool(self._suspend_fn(actor, mode))
    except Exception as exc:
      print(
          json.dumps({
              "event": "suspend_exception",
              "actor": actor,
              "mode": mode,
              "reason": reason,
              "error": f"{type(exc).__name__}: {exc}",
          }),
          flush=True,
      )
    finally:
      status = "ok" if ok else "error"
      with self._lock:
        self._suspending.discard(actor)
        key = (mode, reason, status)
        self.suspend_counts[key] = self.suspend_counts.get(key, 0) + 1
        if ok and actor in self._actors:
          self._actors[actor]["eviction_pending"] = False

  def _default_suspend(self, actor: str, mode: str) -> bool:
    cmd = [
        KUBECTL_ATE_BIN,
        f"--endpoint={API_ENDPOINT}",
        f"--token-file={TOKEN_PATH}",
        "suspend",
        "actor",
        actor,
        "-a",
        self.atespace,
        f"--mode={mode}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    if res.returncode != 0:
      stderr_text = res.stderr.strip()
      if "ACTOR_STATE_SUSPENDED" in stderr_text or "already suspended" in stderr_text.lower():
        return True
      return False
    return True

  def reap_idle_once(self) -> int:
    if self.idle_after <= 0:
      return 0
    now = time.monotonic()
    due = []
    with self._lock:
      for actor, st in self._actors.items():
        if (
            st["needs_suspend"]
            and st["in_flight"] == 0
            and actor not in self._suspending
            and (now - st["last_done"]) >= self.idle_after
        ):
          due.append(actor)
    for actor in due:
      self.trigger_suspend(actor, mode=self.suspend_mode, reason="idle_timeout")
    return len(due)

  def stats_dict(self) -> Dict[str, Any]:
    with self._lock:
      actors_out = []
      for name in sorted(self._actors.keys())[:MAX_TRACKED_UI_ACTORS]:
        st = self._actors[name]
        if st["in_flight"] > 0:
          ui_state = "running"
        elif name in self._suspending:
          ui_state = "suspending"
        elif st["eviction_pending"]:
          ui_state = "eviction_pending"
        elif st["hits"] > 0:
          ui_state = "ready"
        else:
          ui_state = "idle"
        actors_out.append({
            "name": name,
            "state": ui_state,
            "runtime_hint": st["runtime_hint"],
            "kernel_release": st["kernel_release"],
            "boot_id": st["boot_id"],
            "eviction_pending": st["eviction_pending"],
            "ticket": st["ticket"],
            "module": st["module"],
            "tests_passed": st["tests_passed"],
            "oom_isolated": st["oom_isolated"],
            "pr_sub": st["pr_sub"],
            "jwt_kid": st["jwt_kid"],
            "gcs_status": st["gcs_status"],
            "last_status": st["last_status"],
            "last_latency_ms": st["last_latency_ms"],
            "hits": st["hits"],
        })
      return {
          "atespace": self.atespace,
          "idle_after_seconds": self.idle_after,
          "suspend_mode": self.suspend_mode,
          "requests": dict(self.req_counts),
          "oom_isolated_total": self.oom_isolated_total,
          "gcs_uploads": dict(self.gcs_counts),
          "suspends": [
              {"mode": k[0], "reason": k[1], "status": k[2], "count": v}
              for k, v in sorted(self.suspend_counts.items())
          ],
          "actors": actors_out,
      }

  def prometheus_metrics(self) -> str:
    s = self.stats_dict()
    lines = [
        "# HELP fleet_gateway_requests_total Inbound fleet requests by bounded HTTP outcome.",
        "# TYPE fleet_gateway_requests_total counter",
    ]
    for outcome, count in sorted(s["requests"].items()):
      lines.append(f'fleet_gateway_requests_total{{outcome="{outcome}"}} {count}')
    lines.extend([
        "# HELP fleet_gateway_oom_isolated_total Verified MicroVM sidecar OOM isolations.",
        "# TYPE fleet_gateway_oom_isolated_total counter",
        f'fleet_gateway_oom_isolated_total {s["oom_isolated_total"]}',
        "# HELP fleet_gateway_gcs_uploads_total WIF GCS upload results by bounded HTTP status.",
        "# TYPE fleet_gateway_gcs_uploads_total counter",
    ])
    for code, count in sorted(s["gcs_uploads"].items()):
      lines.append(f'fleet_gateway_gcs_uploads_total{{status="{code}"}} {count}')
    lines.extend([
        "# HELP fleet_gateway_suspends_total Actor suspend operations by mode, reason, and status.",
        "# TYPE fleet_gateway_suspends_total counter",
    ])
    for item in s["suspends"]:
      lines.append(
          f'fleet_gateway_suspends_total{{mode="{item["mode"]}",reason="{item["reason"]}",status="{item["status"]}"}} {item["count"]}'
      )
    return "\n".join(lines) + "\n"


def parse_actor_route(raw_path: str) -> Optional[Tuple[str, str]]:
  """Strictly validate `/actors/<actor>/<allowed_path>` to prevent SSRF."""
  path_only = raw_path.split("?", 1)[0]
  parts = path_only.strip("/").split("/")
  if len(parts) != 3 or parts[0] != "actors":
    return None
  actor = parts[1]
  subpath = "/" + parts[2]
  if not ACTOR_NAME_RE.match(actor):
    return None
  for allowed in ALLOWED_ACTOR_PATHS:
    if subpath == allowed:
      return actor, allowed
  return None


def forward_to_router(
    actor: str,
    target_path: str,
    method: str,
    body: bytes,
    atespace: str,
    ssl_reloader: SSLContextReloader,
) -> Tuple[int, str, bytes]:
  """Forward request over SPIFFE mTLS to atenet-router using `ate-target-actor`."""
  conn = http.client.HTTPSConnection(
      ROUTER_HOST,
      ROUTER_PORT,
      timeout=UPSTREAM_TIMEOUT_SECONDS,
      context=ssl_reloader.get_context(),
  )
  headers = {
      "Host": ROUTER_HOST,
      "ate-target-actor": f"{atespace}/{actor}",
      "Accept": "application/json",
  }
  if method == "POST":
    headers["Content-Type"] = "application/json"
  try:
    conn.request(method, target_path, body=body if method == "POST" else None, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    ctype = resp.getheader("Content-Type", "application/json")
    return resp.status, ctype, payload
  finally:
    conn.close()


def fetch_pr_submissions(pr_gate_url: str) -> Tuple[int, bytes]:
  req = urllib.request.Request(f"{pr_gate_url}/submissions", headers={"Accept": "application/json"})
  try:
    with urllib.request.urlopen(req, timeout=5.0) as resp:
      return int(resp.status), resp.read()
  except Exception as exc:
    print(
        json.dumps({
            "event": "pr_gate_fetch_error",
            "error_type": type(exc).__name__,
            "detail": str(exc)[:300],
        }),
        flush=True,
    )
    return 502, json.dumps({
        "error": "pr-gate unreachable",
        "cached_jwks_kids": [],
        "accepted_count": 0,
        "rejected_count": 0,
        "submissions": [],
    }).encode("utf-8")


def make_handler(state: FleetGatewayState, forward_fn, pr_fetcher=None):
  fetch_pr = pr_fetcher or (lambda: fetch_pr_submissions(PR_GATE_URL))

  class GatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
      del fmt, args

    def _send(self, code: int, ctype: str, data: bytes) -> None:
      self.send_response(code)
      self.send_header("Content-Type", ctype)
      self.send_header("Content-Length", str(len(data)))
      self.end_headers()
      self.wfile.write(data)

    def _handle_actor_request(self, method: str) -> None:
      parsed = parse_actor_route(self.path)
      if parsed is None:
        self._send(404, "application/json", b'{"error":"invalid actor route"}')
        return
      actor, target_path = parsed
      length = int(self.headers.get("Content-Length", "0"))
      body = self.rfile.read(length) if length > 0 else b""

      state.record_request_start(actor)
      t0 = time.monotonic()
      status = 502
      doc: Optional[Dict[str, Any]] = None
      try:
        status, ctype, payload = forward_fn(actor, target_path, method, body)
        try:
          parsed_doc = json.loads(payload.decode("utf-8", errors="replace"))
          if isinstance(parsed_doc, dict):
            doc = parsed_doc
        except json.JSONDecodeError:
          pass
        self._send(status, ctype, payload)
      except Exception as exc:
        print(
            json.dumps({
                "event": "upstream_router_error",
                "actor": actor,
                "error_type": type(exc).__name__,
                "detail": str(exc)[:300],
            }),
            flush=True,
        )
        err_body = json.dumps({"error": "upstream router error"}).encode()
        self._send(502, "application/json", err_body)
      finally:
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        state.record_request_end(actor, target_path, status, doc=doc, latency_ms=elapsed_ms)

    def do_GET(self):
      path_only = self.path.split("?", 1)[0]
      if path_only in ("/", "/index.html"):
        if DASHBOARD_HTML_PATH.is_file():
          self._send(200, "text/html; charset=utf-8", DASHBOARD_HTML_PATH.read_bytes())
        else:
          self._send(404, "text/plain", b"dashboard.html not found")
        return
      if path_only == "/healthz":
        self._send(200, "application/json", b'{"status":"ok"}')
        return
      if path_only == "/stats":
        self._send(200, "application/json", json.dumps(state.stats_dict(), indent=2).encode())
        return
      if path_only == "/pr-submissions":
        code, payload = fetch_pr()
        self._send(code, "application/json", payload)
        return
      if path_only == "/metrics":
        self._send(200, "text/plain; version=0.0.4", state.prometheus_metrics().encode())
        return
      self._handle_actor_request("GET")

    def do_POST(self):
      self._handle_actor_request("POST")

  return GatewayHandler


def _reaper_loop(state: FleetGatewayState, stop_event: threading.Event) -> None:
  while not stop_event.is_set():
    try:
      state.reap_idle_once()
    except Exception as exc:
      print(json.dumps({"event": "reaper_error", "error": str(exc)}), flush=True)
    stop_event.wait(REAP_INTERVAL_SECONDS)


def main() -> None:
  state = FleetGatewayState(
      atespace=ATESPACE,
      idle_after=IDLE_AFTER_SECONDS,
      suspend_mode=SUSPEND_MODE,
  )
  ssl_reloader = SSLContextReloader(CA_BUNDLE_PATH, CERT_BUNDLE_PATH)

  def _fwd(actor: str, target_path: str, method: str, body: bytes):
    return forward_to_router(actor, target_path, method, body, ATESPACE, ssl_reloader)

  stop_event = threading.Event()
  reaper = threading.Thread(target=_reaper_loop, args=(state, stop_event), daemon=True)
  reaper.start()

  server = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(state, _fwd))
  print(
      json.dumps({
          "event": "fleet_gateway_started",
          "port": PORT,
          "atespace": ATESPACE,
          "router": f"{ROUTER_HOST}:{ROUTER_PORT}",
          "pr_gate": PR_GATE_URL,
      }),
      flush=True,
  )
  try:
    server.serve_forever()
  finally:
    stop_event.set()
    server.server_close()


if __name__ == "__main__":
  main()
