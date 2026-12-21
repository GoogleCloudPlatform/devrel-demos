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

"""Lightweight idle-suspend and eviction-aware gateway for Agent Substrate Actors.

Agent Substrate deliberately leaves idle-suspend policy to the application layer.
This pure-stdlib gateway routes HTTP requests through each actor's
`kubectl ate proxy actor` tunnel (backed by atenet-router Request Parking) and
automatically suspends actors once they have been idle for IDLE_AFTER seconds,
or immediately with `--mode=sync` if an actor reports `eviction_pending: true`.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request


def parse_actor_map(spec: str) -> dict:
  mapping = {}
  for entry in spec.split(","):
    entry = entry.strip()
    if not entry:
      continue
    name, port_str = entry.split(":", 1)
    mapping[name.strip()] = int(port_str.strip())
  return mapping


class ActorLifecycleManager:
  """Tracks per-actor activity and invokes kubectl ate suspend when idle."""

  def __init__(
      self,
      atespace: str,
      actor_ports: dict,
      idle_after: float = 3.0,
      suspend_mode: str = "async",
      kubectl_bin: str = "kubectl",
      reap_interval: float = 0.5,
  ):
    self.atespace = atespace
    self.actor_ports = dict(actor_ports)
    self.idle_after = idle_after
    self.suspend_mode = suspend_mode
    self.kubectl_bin = kubectl_bin
    self.reap_interval = reap_interval
    self._lock = threading.Lock()
    self._in_flight = {a: 0 for a in actor_ports}
    self._last_done = {}
    self._suspending = set()
    self._suspend_count = {a: 0 for a in actor_ports}
    self._stop = threading.Event()
    self._thread = None

  def start(self) -> None:
    self._thread = threading.Thread(target=self._reap_loop, daemon=True)
    self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    if self._thread:
      self._thread.join(timeout=2.0)

  def begin_request(self, actor: str) -> None:
    with self._lock:
      self._in_flight[actor] = self._in_flight.get(actor, 0) + 1

  def end_request(self, actor: str, eviction_pending: bool = False) -> None:
    trigger_sync = False
    with self._lock:
      self._in_flight[actor] = max(0, self._in_flight.get(actor, 1) - 1)
      if eviction_pending and actor not in self._suspending:
        self._suspending.add(actor)
        self._last_done.pop(actor, None)
        trigger_sync = True
      else:
        self._last_done[actor] = time.monotonic()
    if trigger_sync:
      threading.Thread(
          target=self._suspend_actor,
          args=(actor, "sync", "eviction_pending"),
          daemon=True,
      ).start()

  def snapshot_stats(self) -> dict:
    with self._lock:
      return {
          "atespace": self.atespace,
          "idle_after_seconds": self.idle_after,
          "actors": sorted(self.actor_ports.keys()),
          "in_flight": dict(self._in_flight),
          "suspend_count": dict(self._suspend_count),
      }

  def _reap_loop(self) -> None:
    while not self._stop.wait(self.reap_interval):
      now = time.monotonic()
      due = []
      with self._lock:
        for actor, last_ts in list(self._last_done.items()):
          if (
              self._in_flight.get(actor, 0) == 0
              and actor not in self._suspending
              and (now - last_ts) >= self.idle_after
          ):
            self._suspending.add(actor)
            self._last_done.pop(actor, None)
            due.append(actor)
      for actor in due:
        threading.Thread(
            target=self._suspend_actor,
            args=(actor, self.suspend_mode, "idle_timeout"),
            daemon=True,
        ).start()

  def _suspend_actor(self, actor: str, mode: str, reason: str) -> None:
    cmd = [
        self.kubectl_bin,
        "ate",
        "suspend",
        "actor",
        actor,
        "-a",
        self.atespace,
    ]
    if mode == "sync":
      cmd.append("--mode=sync")
    t0 = time.monotonic()
    try:
      proc = subprocess.run(
          cmd,
          capture_output=True,
          text=True,
          timeout=60,
          check=False,
      )
      ok = proc.returncode == 0
      detail = (proc.stderr or proc.stdout or "").strip()[:200]
    except Exception as exc:
      ok = False
      detail = f"{type(exc).__name__}: {exc}"
    finally:
      with self._lock:
        self._suspending.discard(actor)
        if ok:
          self._suspend_count[actor] = self._suspend_count.get(actor, 0) + 1
    print(
        json.dumps({
            "event": "auto_suspend",
            "actor": actor,
            "reason": reason,
            "mode": mode,
            "ok": ok,
            "duration_s": round(time.monotonic() - t0, 3),
            "detail": detail,
        }),
        file=sys.stdout,
        flush=True,
    )


def make_handler(manager: ActorLifecycleManager):
  class GatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
      del fmt, args

    def _send_json(self, status: int, payload: dict) -> None:
      body = json.dumps(payload).encode("utf-8")
      self.send_response(status)
      self.send_header("Content-Type", "application/json")
      self.send_header("Content-Length", str(len(body)))
      self.end_headers()
      self.wfile.write(body)

    def _forward(self, method: str) -> None:
      if self.path == "/healthz":
        self._send_json(200, {"status": "ok", **manager.snapshot_stats()})
        return
      parts = self.path.split("/", 3)
      if len(parts) < 4 or parts[1] != "actors":
        self._send_json(404, {"error": "expected /actors/<actor>/<path>"})
        return
      actor, subpath = parts[2], parts[3]
      port = manager.actor_ports.get(actor)
      if port is None:
        self._send_json(404, {"error": f"unknown actor: {actor}"})
        return

      req_body = None
      if method == "POST":
        length = int(self.headers.get("Content-Length", "0"))
        req_body = self.rfile.read(length) if length > 0 else b""

      target_url = f"http://127.0.0.1:{port}/{subpath}"
      t0 = time.monotonic()
      manager.begin_request(actor)
      eviction_pending = False
      status = 502
      resp_bytes = b""
      content_type = "application/json"
      try:
        headers = {}
        if req_body is not None:
          headers["Content-Type"] = self.headers.get(
              "Content-Type", "application/json"
          )
        req = urllib.request.Request(
            target_url, data=req_body, headers=headers, method=method
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
          status = resp.status
          content_type = resp.headers.get("Content-Type", "application/json")
          resp_bytes = resp.read()
      except urllib.error.HTTPError as exc:
        status = exc.code
        resp_bytes = exc.read()
      except Exception as exc:
        status = 502
        resp_bytes = json.dumps({
            "error": f"upstream proxy error: {type(exc).__name__}: {exc}",
        }).encode("utf-8")
      finally:
        try:
          parsed = json.loads(resp_bytes.decode("utf-8", errors="replace"))
          if isinstance(parsed, dict):
            eviction_pending = bool(parsed.get("eviction_pending", False))
        except ValueError:
          pass
        manager.end_request(actor, eviction_pending=eviction_pending)

      print(
          json.dumps({
              "event": "proxy_request",
              "actor": actor,
              "method": method,
              "path": f"/{subpath}",
              "status": status,
              "latency_s": round(time.monotonic() - t0, 3),
          }),
          file=sys.stdout,
          flush=True,
      )
      self.send_response(status)
      self.send_header("Content-Type", content_type)
      self.send_header("Content-Length", str(len(resp_bytes)))
      self.end_headers()
      self.wfile.write(resp_bytes)

    def do_GET(self):  # noqa: N802
      self._forward("GET")

    def do_POST(self):  # noqa: N802
      self._forward("POST")

  return GatewayHandler


def main() -> None:
  parser = argparse.ArgumentParser(description="Agent Substrate idle-suspend gateway")
  parser.add_argument("--host", default="127.0.0.1")
  parser.add_argument("--port", type=int, default=int(os.environ.get("GATEWAY_PORT", "8080")))
  parser.add_argument("--atespace", default=os.environ.get("ATESPACE", "triage-lab"))
  parser.add_argument(
      "--actors",
      default=os.environ.get(
          "ACTOR_PORTS", "dev-alice:8101,dev-bob:8102,dev-carol:8103"
      ),
  )
  parser.add_argument(
      "--idle-after",
      type=float,
      default=float(os.environ.get("IDLE_AFTER", "3")),
  )
  parser.add_argument(
      "--suspend-mode",
      choices=("async", "sync"),
      default=os.environ.get("SUSPEND_MODE", "async"),
  )
  args = parser.parse_args()

  actor_ports = parse_actor_map(args.actors)
  manager = ActorLifecycleManager(
      atespace=args.atespace,
      actor_ports=actor_ports,
      idle_after=args.idle_after,
      suspend_mode=args.suspend_mode,
  )
  manager.start()
  server = ThreadingHTTPServer((args.host, args.port), make_handler(manager))
  print(
      json.dumps({
          "event": "gateway_started",
          "listen": f"http://{args.host}:{args.port}",
          "atespace": args.atespace,
          "idle_after": args.idle_after,
          "actors": actor_ports,
      }),
      file=sys.stdout,
      flush=True,
  )
  try:
    server.serve_forever()
  except KeyboardInterrupt:
    pass
  finally:
    manager.stop()
    server.server_close()


if __name__ == "__main__":
  main()
