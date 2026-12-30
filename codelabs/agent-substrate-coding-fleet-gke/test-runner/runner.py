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

"""Isolated test-runner sidecar container for MicroVM coding Actors.

Runs inside the same MicroVM Actor as `agent`, sharing `/workspace`, but capped
by its own guest kernel cgroup (`containers[1].resources.limits.memoryBytes`).
When an untrusted test or `/memory-bomb` exceeds this container's RAM ceiling,
the Linux guest kernel OOM-kills only the runaway test process inside this
container while `agent` (and this daemon) remain alive.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from typing import Any, Dict, Optional

WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR", "/workspace"))
REPO_DIR = WORKSPACE_DIR / "repo"
RUNNER_PORT = int(os.environ.get("RUNNER_PORT", "8081"))
ALLOWED_MODULES = ("billing", "tax", "discount", "all")


def read_cgroup_stats() -> Dict[str, Any]:
  """Read cgroup v2 or v1 memory ceiling and OOM-kill counter."""
  mem_max: Optional[int] = None
  oom_kills: Optional[int] = None
  version = "unknown"

  v2_max = Path("/sys/fs/cgroup/memory.max")
  v2_events = Path("/sys/fs/cgroup/memory.events")
  if v2_max.exists():
    version = "v2"
    try:
      raw = v2_max.read_text(encoding="utf-8").strip()
      if raw.isdigit():
        mem_max = int(raw)
    except OSError:
      pass
    if v2_events.exists():
      try:
        for line in v2_events.read_text(encoding="utf-8").splitlines():
          parts = line.split()
          if len(parts) == 2 and parts[0] == "oom_kill" and parts[1].isdigit():
            oom_kills = int(parts[1])
      except OSError:
        pass
  else:
    v1_max = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    v1_oom = Path("/sys/fs/cgroup/memory/memory.oom_control")
    if v1_max.exists():
      version = "v1"
      try:
        raw = v1_max.read_text(encoding="utf-8").strip()
        if raw.isdigit() and int(raw) < (1 << 60):
          mem_max = int(raw)
      except OSError:
        pass
    if v1_oom.exists():
      try:
        for line in v1_oom.read_text(encoding="utf-8").splitlines():
          parts = line.split()
          if len(parts) == 2 and parts[0] == "oom_kill" and parts[1].isdigit():
            oom_kills = int(parts[1])
      except OSError:
        pass

  return {
      "cgroup_version": version,
      "memory_max_bytes": mem_max,
      "oom_kills": oom_kills,
  }


def run_unit_tests(module: str) -> Dict[str, Any]:
  target = module if module in ALLOWED_MODULES else "all"
  suite_path = REPO_DIR / "test_suite.py"
  if not suite_path.is_file():
    return {
        "passed": False,
        "returncode": 2,
        "stdout": "",
        "stderr": f"test_suite.py not found under {REPO_DIR}",
        "cgroup": read_cgroup_stats(),
    }
  proc = subprocess.run(
      [sys.executable, str(suite_path), target],
      cwd=str(REPO_DIR),
      capture_output=True,
      text=True,
      timeout=15,
      check=False,
  )
  return {
      "passed": proc.returncode == 0,
      "returncode": proc.returncode,
      "module": target,
      "stdout": (proc.stdout + "\n" + proc.stderr).strip()[-1200:],
      "cgroup": read_cgroup_stats(),
  }


def run_memory_bomb(allocate_mb: int) -> Dict[str, Any]:
  """Spawn a child subprocess that touches `allocate_mb` MiB of anonymous RAM."""
  mb = max(16, min(int(allocate_mb), 512))
  before = read_cgroup_stats()
  child_code = (
      "import sys\n"
      f"target_mb = {mb}\n"
      "blocks = []\n"
      "for i in range(target_mb // 4):\n"
      "  b = bytearray(4 * 1024 * 1024)\n"
      "  for off in range(0, len(b), 4096):\n"
      "    b[off] = (i + 1) & 0xFF\n"
      "  blocks.append(b)\n"
      "print(f'allocated {len(blocks) * 4} MiB without OOM')\n"
  )
  proc = subprocess.run(
      [sys.executable, "-c", child_code],
      capture_output=True,
      text=True,
      timeout=20,
      check=False,
  )
  after = read_cgroup_stats()
  delta = None
  if before.get("oom_kills") is not None and after.get("oom_kills") is not None:
    delta = after["oom_kills"] - before["oom_kills"]
  oom_killed = (proc.returncode == -9) or (proc.returncode == 137) or (delta is not None and delta > 0)
  return {
      "allocated_target_mb": mb,
      "child_returncode": proc.returncode,
      "oom_killed": oom_killed,
      "oom_kills_delta": delta,
      "cgroup_before": before,
      "cgroup_after": after,
      "runner_pid": os.getpid(),
      "runner_alive": True,
      "stdout": proc.stdout.strip()[:200],
      "stderr": proc.stderr.strip()[:200],
  }


class RunnerHandler(BaseHTTPRequestHandler):
  def log_message(self, fmt, *args):
    del fmt, args

  def _send_json(self, status: int, body: Dict[str, Any]) -> None:
    data = json.dumps(body).encode("utf-8")
    self.send_response(status)
    self.send_header("Content-Type", "application/json")
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def _read_json(self) -> Dict[str, Any]:
    length = int(self.headers.get("Content-Length", "0"))
    raw = self.rfile.read(length) if length > 0 else b"{}"
    try:
      parsed = json.loads(raw.decode("utf-8", errors="replace"))
      return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
      return {}

  def do_GET(self):
    path_only = self.path.split("?", 1)[0]
    if path_only == "/healthz":
      self._send_json(200, {
          "status": "ok",
          "pid": os.getpid(),
          "cgroup": read_cgroup_stats(),
      })
      return
    self._send_json(404, {"error": "not found"})

  def do_POST(self):
    path_only = self.path.split("?", 1)[0]
    body = self._read_json()
    if path_only == "/run-tests":
      module = str(body.get("module", "all")).strip().lower()
      self._send_json(200, run_unit_tests(module))
      return
    if path_only == "/memory-bomb":
      allocate_mb = int(body.get("allocate_mb", 192))
      self._send_json(200, run_memory_bomb(allocate_mb))
      return
    self._send_json(404, {"error": "not found"})


def _handle_sigterm(signum, frame) -> None:
  del signum, frame
  # Multi-container Agent Substrate eviction contract: ateworker forwards SIGTERM
  # to EVERY container on Worker Pod drain. Stay alive so the suspended MEMORY
  # snapshot preserves test-runner and its wakeupProbe passes on cross-pod resume!
  print(json.dumps({"event": "sigterm_received", "component": "test-runner", "action": "staying_alive"}), flush=True)


def main() -> None:
  signal.signal(signal.SIGTERM, _handle_sigterm)
  server = ThreadingHTTPServer(("0.0.0.0", RUNNER_PORT), RunnerHandler)
  print(json.dumps({"event": "test_runner_started", "port": RUNNER_PORT}), flush=True)
  try:
    server.serve_forever()
  finally:
    server.server_close()


if __name__ == "__main__":
  main()
