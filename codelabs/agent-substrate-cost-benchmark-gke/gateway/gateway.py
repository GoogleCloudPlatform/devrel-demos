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

"""In-cluster SPIFFE mTLS gateway + idle reaper for Agent Substrate on GKE.

Routes `/actors/<actor>/<path>` to `https://atenet-router.ate-system.svc:443`
using the `ate-target-actor: <atespace>/<actor>` header and projected Kubernetes
PodCertificate mTLS credentials. Tracks per-actor idle windows and suspends idle
actors using `SUSPEND_MODE` (`sync` or `async`), while always forcing `--mode=sync`
when an actor reports `eviction_pending: true`.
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
from typing import Any, Dict, Optional, Tuple

ATESPACE = os.environ.get("ATESPACE", "triage-bench")
ROUTER_HOST = os.environ.get("ROUTER_HOST", "atenet-router.ate-system.svc")
ROUTER_PORT = int(os.environ.get("ROUTER_PORT", "443"))
API_ENDPOINT = os.environ.get("ATE_API_ENDPOINT", "api.ate-system.svc:443")
CA_BUNDLE_PATH = os.environ.get("ATE_CA_BUNDLE", "/var/run/ate/ca.crt")
CERT_BUNDLE_PATH = os.environ.get("ATE_CERT_BUNDLE", "/var/run/ate/credential-bundle.pem")
TOKEN_PATH = os.environ.get("ATE_TOKEN_PATH", "/var/run/ate/token")
KUBECTL_ATE_BIN = os.environ.get("KUBECTL_ATE_BIN", "kubectl-ate")

IDLE_AFTER_SECONDS = float(os.environ.get("IDLE_AFTER_SECONDS", "30.0"))
SUSPEND_MODE = os.environ.get("SUSPEND_MODE", "sync").strip().lower()
if SUSPEND_MODE not in ("sync", "async"):
  SUSPEND_MODE = "sync"
REAP_INTERVAL_SECONDS = float(os.environ.get("REAP_INTERVAL_SECONDS", "0.25"))
UPSTREAM_TIMEOUT_SECONDS = float(os.environ.get("UPSTREAM_TIMEOUT_SECONDS", "15.0"))
PORT = int(os.environ.get("PORT", "8080"))
ACTOR_COUNT = int(os.environ.get("ACTOR_COUNT", "24"))
DASHBOARD_HTML_PATH = Path(__file__).resolve().parent / "dashboard.html"
MAX_TRACKED_UI_ACTORS = 64

ACTOR_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# Static allowlist prevents SSRF path traversal to unintended upstream paths.
ALLOWED_ACTOR_PATHS = ("/readyz", "/state", "/triage", "/chat")


class SSLContextReloader:
  """Reloads projected podCertificate & clusterTrustBundle when kubelet rotates files."""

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


class GatewayState:
  """Thread-safe actor activity tracker, suspend executor, and bounded-label metrics."""

  def __init__(
      self,
      atespace: str,
      idle_after: float,
      suspend_mode: str,
      suspend_fn=None,
  ):
    self.atespace = atespace
    self.idle_after = idle_after
    self.suspend_mode = suspend_mode
    self._suspend_fn = suspend_fn or self._default_suspend
    self._lock = threading.Lock()
    self._actors: Dict[str, Dict[str, Any]] = {}
    self._suspending: set[str] = set()
    self._pool = ThreadPoolExecutor(max_workers=16)

    # Strictly bounded metric labels — NEVER actor_id!
    self.req_counts: Dict[str, int] = {"200": 0, "503": 0, "other_error": 0}
    self.suspend_counts: Dict[Tuple[str, str, str], int] = {}

  def record_request_start(self, actor: str) -> None:
    now = time.monotonic()
    with self._lock:
      st = self._actors.setdefault(
          actor,
          {
              "in_flight": 0,
              "last_done": now,
              "needs_suspend": False,
              "last_status": None,
              "last_latency_ms": None,
              "last_suspend_mode": None,
              "hits": 0,
          },
      )
      st["in_flight"] += 1
      st["needs_suspend"] = False

  def record_request_end(
      self,
      actor: str,
      status: int,
      eviction_pending: bool = False,
      latency_ms: Optional[float] = None,
  ) -> None:
    now = time.monotonic()
    with self._lock:
      if 200 <= status < 300:
        self.req_counts["200"] += 1
      elif status == 503:
        self.req_counts["503"] += 1
      else:
        self.req_counts["other_error"] += 1

      st = self._actors.setdefault(
          actor,
          {
              "in_flight": 1,
              "last_done": now,
              "needs_suspend": False,
              "last_status": None,
              "last_latency_ms": None,
              "last_suspend_mode": None,
              "hits": 0,
          },
      )
      st["in_flight"] = max(0, st["in_flight"] - 1)
      st["last_done"] = now
      st["last_status"] = status
      st["hits"] = int(st.get("hits", 0)) + 1
      if latency_ms is not None:
        st["last_latency_ms"] = round(latency_ms, 1)
      if status != 503:
        st["needs_suspend"] = True

    if eviction_pending:
      # Contract: SIGTERM eviction MUST always use --mode=sync regardless of idle SUSPEND_MODE.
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
    except Exception as exc:  # pylint: disable=broad-exception-caught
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
          self._actors[actor]["last_suspend_mode"] = mode
        elif not ok and actor in self._actors:
          self._actors[actor]["needs_suspend"] = True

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
      print(
          json.dumps({
              "event": "suspend_error",
              "actor": actor,
              "mode": mode,
              "stderr": stderr_text[:200],
          }),
          flush=True,
      )
      return False
    return True

  def reap_idle_once(self) -> int:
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
      active_tracked = sum(1 for st in self._actors.values() if st["needs_suspend"] or st["in_flight"] > 0)
      suspends = [
          {"mode": k[0], "reason": k[1], "status": k[2], "count": v}
          for k, v in sorted(self.suspend_counts.items())
      ]
      actors_snapshot = []
      for name in sorted(self._actors.keys())[:MAX_TRACKED_UI_ACTORS]:
        st = self._actors[name]
        if st["in_flight"] > 0:
          ui_state = "running"
        elif name in self._suspending:
          ui_state = "suspending"
        elif st["needs_suspend"]:
          ui_state = "warm_idle"
        elif st.get("last_status") == 503:
          ui_state = "saturated_503"
        elif st.get("last_status") is not None and not (200 <= int(st["last_status"]) < 300):
          ui_state = "error"
        else:
          ui_state = "suspended"
        actors_snapshot.append({
            "name": name,
            "state": ui_state,
            "last_status": st.get("last_status"),
            "last_latency_ms": st.get("last_latency_ms"),
            "last_suspend_mode": st.get("last_suspend_mode"),
            "hits": st.get("hits", 0),
        })
      return {
          "atespace": self.atespace,
          "actor_count": ACTOR_COUNT,
          "idle_after_seconds": self.idle_after,
          "suspend_mode": self.suspend_mode,
          "requests": dict(self.req_counts),
          "suspends": suspends,
          "active_tracked_actors": active_tracked,
          "actors": actors_snapshot,
      }

  def prometheus_metrics(self) -> str:
    s = self.stats_dict()
    lines = [
        "# HELP triage_gateway_requests_total Inbound actor requests by bounded HTTP outcome.",
        "# TYPE triage_gateway_requests_total counter",
    ]
    for outcome, count in sorted(s["requests"].items()):
      lines.append(f'triage_gateway_requests_total{{outcome="{outcome}"}} {count}')
    lines.extend([
        "# HELP triage_gateway_suspends_total Actor suspend operations by durability mode, reason, and status.",
        "# TYPE triage_gateway_suspends_total counter",
    ])
    for item in s["suspends"]:
      lines.append(
          f'triage_gateway_suspends_total{{mode="{item["mode"]}",reason="{item["reason"]}",status="{item["status"]}"}} {item["count"]}'
      )
    lines.extend([
        "# HELP triage_gateway_active_tracked_actors Actors currently tracked as active or awaiting idle suspend.",
        "# TYPE triage_gateway_active_tracked_actors gauge",
        f'triage_gateway_active_tracked_actors {s["active_tracked_actors"]}',
        "# HELP triage_gateway_idle_after_seconds Configured idle timeout in seconds.",
        "# TYPE triage_gateway_idle_after_seconds gauge",
        f'triage_gateway_idle_after_seconds {s["idle_after_seconds"]}',
    ])
    return "\n".join(lines) + "\n"


def parse_actor_route(raw_path: str) -> Optional[Tuple[str, str]]:
  """Strictly validate `/actors/<actor>/<allowed_path>` to prevent SSRF or path traversal."""
  path_only = raw_path.split("?", 1)[0]
  parts = path_only.strip("/").split("/")
  if len(parts) != 3 or parts[0] != "actors":
    return None
  actor = parts[1]
  subpath = "/" + parts[2]
  if not ACTOR_NAME_RE.match(actor):
    return None
  # Resolve against static tuple so downstream request path is never tainted.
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


def make_handler(state: GatewayState, forward_fn):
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
      eviction_pending = False
      try:
        status, ctype, payload = forward_fn(actor, target_path, method, body)
        if 200 <= status < 300:
          try:
            doc = json.loads(payload.decode("utf-8", errors="replace"))
            if isinstance(doc, dict) and doc.get("eviction_pending") is True:
              eviction_pending = True
          except json.JSONDecodeError:
            pass
        self._send(status, ctype, payload)
      except Exception as exc:
        err_body = json.dumps({"error": f"upstream router error: {type(exc).__name__}: {exc}"}).encode()
        self._send(502, "application/json", err_body)
      finally:
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        state.record_request_end(actor, status, eviction_pending=eviction_pending, latency_ms=elapsed_ms)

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
      if path_only == "/metrics":
        self._send(200, "text/plain; version=0.0.4", state.prometheus_metrics().encode())
        return
      self._handle_actor_request("GET")

    def do_POST(self):
      self._handle_actor_request("POST")

  return GatewayHandler


def _reaper_loop(state: GatewayState, stop_event: threading.Event) -> None:
  while not stop_event.is_set():
    try:
      state.reap_idle_once()
    except Exception as exc:
      print(json.dumps({"event": "reaper_error", "error": str(exc)}), flush=True)
    stop_event.wait(REAP_INTERVAL_SECONDS)


def main() -> None:
  state = GatewayState(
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
          "event": "gateway_started",
          "port": PORT,
          "atespace": ATESPACE,
          "router": f"{ROUTER_HOST}:{ROUTER_PORT}",
          "idle_after_seconds": IDLE_AFTER_SECONDS,
          "suspend_mode": SUSPEND_MODE,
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
