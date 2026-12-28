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

"""Eviction-safe autonomous coding agent (triage-bot v3) for MicroVM Actors.

Runs as the primary container inside a multi-container MicroVM Actor alongside
a memory-capped `test-runner` sidecar (`127.0.0.1:8081`).
  - Stays alive on SIGTERM via `SubstrateServer.handle_exit` and reports
    `eviction_pending: true` so WorkerPool rolling upgrades suspend cleanly.
  - Delegates untrusted test execution and OOM stress tests to `test-runner`
    over localhost so guest cgroups isolate sidecar OOMs from PID 1.
  - Submits signed PR artifacts to `pr-gate` (`actorJwt` injected by atenet-egress)
    and uploads patches to Google Cloud Storage (RFC 8693 `tokenExchange` WIF
    access token injected by atenet-egress) with zero secrets in the sandbox.
"""

import difflib
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import uvicorn

APP_VERSION = os.environ.get("APP_VERSION", "v3")
WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR", "/workspace"))
SEED_REPO_DIR = Path(os.environ.get("SEED_REPO_DIR", "/opt/seed_repo"))
REPO_DIR = WORKSPACE_DIR / "repo"
TEST_RUNNER_URL = os.environ.get("TEST_RUNNER_URL", "http://127.0.0.1:8081").rstrip("/")
PR_GATE_URL = os.environ.get(
    "PR_GATE_URL", "http://pr-gate.coding-fleet.svc.cluster.local:8080"
).rstrip("/")
SSL_CERT_FILE = os.environ.get("SSL_CERT_FILE", "/etc/ate-certs/ca-bundle.pem")

BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$")
OBJECT_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
# Static allowlist prevents uncontrolled user input from reaching filesystem paths.
ALLOWED_TICKET_PATCHES: Dict[str, str] = {
    "INC-201": "INC-201.patch",
    "INC-202": "INC-202.patch",
    "INC-203": "INC-203.patch",
}

# Deterministic autonomous code fixes for the 3 Checkout & Billing incident modules.
MODULE_FIXES: Dict[str, Dict[str, str]] = {
    "billing": {
        "file": "billing.py",
        "ticket": "INC-201",
        "old": "  # BUG (INC-201): off-by-one threshold excludes orders at exactly 10000 cents.\n  if subtotal_cents > 10000:",
        "new": "  # FIXED (INC-201): apply 10% tier discount at and above 10000 cents.\n  if subtotal_cents >= 10000:",
    },
    "tax": {
        "file": "tax.py",
        "ticket": "INC-202",
        "old": (
            "  # BUG (INC-202): integer floor division truncates fractional cents instead of ROUND_HALF_UP.\n"
            "  _ = (Decimal, ROUND_HALF_UP)\n"
            "  return (amount_cents * rate_bps) // 10000"
        ),
        "new": (
            "  # FIXED (INC-202): use exact Decimal ROUND_HALF_UP for fractional cents.\n"
            "  raw = (Decimal(amount_cents) * Decimal(rate_bps)) / Decimal(10000)\n"
            "  return int(raw.quantize(Decimal('1'), rounding=ROUND_HALF_UP))"
        ),
    },
    "discount": {
        "file": "discount.py",
        "ticket": "INC-203",
        "old": (
            "  # BUG (INC-203): missing lower bound allows negative invoice balances.\n"
            "  return subtotal_cents - credit_cents"
        ),
        "new": (
            "  # FIXED (INC-203): clamp promotional credit balance at zero.\n"
            "  return max(0, subtotal_cents - credit_cents)"
        ),
    },
}

# Lazily initialized per-Actor identity (Golden Snapshot determinism rule).
runtime_state: Dict[str, Any] = {
    "boot_id": None,
    "eviction_pending": False,
    "sigterm_received_at": None,
    "solved_tickets": {},
    "last_oom_test": None,
    "last_pr_submission": None,
    "last_gcs_upload": None,
}

app = FastAPI(title=f"Autonomous Coding Agent ({APP_VERSION})")


def ensure_repo_seeded() -> None:
  """Copy Checkout & Billing seed repository into durable /workspace/repo once."""
  REPO_DIR.mkdir(parents=True, exist_ok=True)
  if not SEED_REPO_DIR.is_dir():
    return
  for src in SEED_REPO_DIR.iterdir():
    if src.is_file():
      dst = REPO_DIR / src.name
      if not dst.exists():
        shutil.copy2(src, dst)


ensure_repo_seeded()


def _ensure_boot_id() -> str:
  if runtime_state["boot_id"] is None:
    runtime_state["boot_id"] = str(uuid.uuid4())[:8]
  return runtime_state["boot_id"]


def read_cgroup_memory_max() -> Optional[int]:
  """Read container cgroup memory limit (supports cgroup v2 and v1)."""
  for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
    try:
      raw = Path(p).read_text(encoding="utf-8").strip()
      if raw.isdigit():
        val = int(raw)
        if val < (1 << 60):
          return val
    except OSError:
      continue
  return None


def detect_kernel_info() -> Dict[str, Any]:
  rel = platform.release()
  ver = platform.version()
  proc_ver = ""
  try:
    proc_ver = Path("/proc/version").read_text(encoding="utf-8").strip()
  except OSError:
    pass
  # gVisor emulates Linux 4.4.0 with a distinctive banner; Cloud Hypervisor
  # MicroVMs boot a real 6.x Linux guest kernel.
  is_gvisor = rel.startswith("4.4.") or "gvisor" in proc_ver.lower()
  runtime_hint = "gvisor" if is_gvisor else "microvm"
  return {
      "kernel_release": rel,
      "kernel_version": ver,
      "proc_version": proc_ver[:180],
      "runtime_hint": runtime_hint,
  }


def mark_eviction_pending() -> None:
  """Catch SIGTERM without exiting PID 1 so rolling upgrades suspend cleanly."""
  runtime_state["eviction_pending"] = True
  runtime_state["sigterm_received_at"] = time.strftime(
      "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
  )
  marker = WORKSPACE_DIR / ".eviction-pending"
  try:
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps({
            "eviction_pending": True,
            "sigterm_received_at": runtime_state["sigterm_received_at"],
        }),
        encoding="utf-8",
    )
  except OSError:
    pass
  print(
      json.dumps({
          "event": "sigterm_received",
          "app_version": APP_VERSION,
          "boot_id": runtime_state["boot_id"],
          "eviction_pending": True,
          "action": "staying_alive_for_sync_suspend",
      }),
      file=sys.stdout,
      flush=True,
  )


class SubstrateServer(uvicorn.Server):
  """Override uvicorn.Server.handle_exit so SIGTERM never kills PID 1."""

  def handle_exit(self, sig: int, frame) -> None:
    if sig == signal.SIGTERM:
      mark_eviction_pending()
      return
    super().handle_exit(sig, frame)


def _http_json(
    url: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 20.0,
    ssl_ctx: Optional[ssl.SSLContext] = None,
) -> tuple[int, Dict[str, Any]]:
  data = json.dumps(payload).encode("utf-8") if payload is not None else None
  req_headers = {"Accept": "application/json"}
  if data is not None:
    req_headers["Content-Type"] = "application/json"
  if headers:
    req_headers.update(headers)
  req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
  try:
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp:
      raw = resp.read().decode("utf-8", errors="replace")
      try:
        return int(resp.status), json.loads(raw) if raw.strip() else {}
      except json.JSONDecodeError:
        return int(resp.status), {"raw": raw[:400]}
  except urllib.error.HTTPError as exc:
    code = int(exc.code)
    print(
        json.dumps({"event": "upstream_http_error", "url": url, "status": code}),
        file=sys.stdout,
        flush=True,
    )
    return code, {"error": f"upstream returned HTTP {code}"}
  except Exception as exc:
    print(
        json.dumps({
            "event": "upstream_request_error",
            "url": url,
            "error_type": type(exc).__name__,
            "detail": str(exc)[:300],
        }),
        file=sys.stdout,
        flush=True,
    )
    return 0, {"error": "upstream request failed"}


def _build_egress_ssl_context() -> ssl.SSLContext:
  if SSL_CERT_FILE and Path(SSL_CERT_FILE).is_file():
    return ssl.create_default_context(cafile=SSL_CERT_FILE)
  return ssl.create_default_context()


class SolveRequest(BaseModel):
  ticket: str = Field(default="INC-201", max_length=32)
  module: str = Field(default="billing", max_length=32)
  submit_pr: bool = Field(default=False)
  upload_gcs: bool = Field(default=False)
  bucket: Optional[str] = Field(default=None, max_length=64)


class OomTestRequest(BaseModel):
  allocate_mb: int = Field(default=192, ge=32, le=512)


class SubmitPrRequest(BaseModel):
  ticket: str = Field(default="INC-201", max_length=32)


class UploadGcsRequest(BaseModel):
  bucket: str = Field(..., max_length=64)
  object_name: str = Field(default="patches/INC-201.patch", max_length=128)
  ticket: str = Field(default="INC-201", max_length=32)


@app.get("/readyz")
async def readyz():
  # wakeupProbe runs once per ResumeActor on the new Worker Pod (never while RUNNING).
  # Clear any eviction_pending flag captured inside a MEMORY snapshot from an evicted pod.
  if runtime_state["eviction_pending"]:
    runtime_state["eviction_pending"] = False
  return {"status": "ready", "app_version": APP_VERSION}


@app.get("/state")
async def get_state():
  boot_id = _ensure_boot_id()
  ensure_repo_seeded()
  kinfo = detect_kernel_info()
  runner_status, runner_body = _http_json(f"{TEST_RUNNER_URL}/healthz", timeout=3.0)
  files = sorted(
      str(p.relative_to(WORKSPACE_DIR))
      for p in WORKSPACE_DIR.rglob("*")
      if p.is_file()
      and not p.name.startswith(".")
      and "__pycache__" not in p.parts
      and p.suffix != ".pyc"
  )
  has_real_creds = bool(
      os.environ.get("GOOGLE_API_KEY")
      or os.environ.get("GEMINI_API_KEY")
      or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
  )
  return {
      "app_version": APP_VERSION,
      "boot_id": boot_id,
      "pid": os.getpid(),
      **kinfo,
      "cgroup_memory_max_bytes": read_cgroup_memory_max(),
      "test_runner_healthy": runner_status == 200,
      "test_runner": runner_body if runner_status == 200 else {"error": runner_body.get("error", "unreachable")},
      "eviction_pending": runtime_state["eviction_pending"],
      "sigterm_received_at": runtime_state["sigterm_received_at"],
      "solved_tickets": runtime_state["solved_tickets"],
      "last_oom_test": runtime_state["last_oom_test"],
      "last_pr_submission": runtime_state["last_pr_submission"],
      "last_gcs_upload": runtime_state["last_gcs_upload"],
      "workspace_files": files,
      "has_real_credentials": has_real_creds,
  }


def _resolve_patch_file(ticket: str) -> tuple[str, Path]:
  """Map a supported ticket ID to a static patch filename inside REPO_DIR."""
  patch_name = ALLOWED_TICKET_PATCHES.get(ticket)
  if patch_name is None:
    raise HTTPException(
        status_code=400,
        detail="Unsupported ticket identifier. Choose INC-201, INC-202, or INC-203.",
    )
  return patch_name, REPO_DIR / patch_name


def _do_submit_pr(ticket: str) -> Dict[str, Any]:
  _, patch_path = _resolve_patch_file(ticket)
  patch_text = (
      patch_path.read_text(encoding="utf-8", errors="replace")
      if patch_path.is_file()
      else f"# verification submission for {ticket}\n"
  )
  patch_sha = hashlib.sha256(patch_text.encode("utf-8")).hexdigest()[:16]
  status, body = _http_json(
      f"{PR_GATE_URL}/submit",
      method="POST",
      payload={
          "ticket": ticket,
          "patch_sha": patch_sha,
          "patch_bytes": len(patch_text.encode("utf-8")),
          "patch_preview": patch_text[:600],
      },
      # Placeholder header overwritten out-of-band by atenet-egress with ES256 actorJwt.
      headers={"Authorization": "Bearer injected-by-atenet"},
      timeout=15.0,
  )
  result = {
      "ok": status == 200 and bool(body.get("accepted")),
      "status": status,
      "ticket": ticket,
      "patch_sha": patch_sha,
      "pr_sub": body.get("pr_sub") or body.get("actor_sub"),
      "jwt_kid": body.get("jwt_kid") or body.get("kid"),
      "alg": body.get("alg"),
      "actor_uid": body.get("actor_uid"),
      "error": body.get("error") if status != 200 else None,
      "eviction_pending": runtime_state["eviction_pending"],
  }
  runtime_state["last_pr_submission"] = result
  return result


def _do_upload_gcs(bucket: str, object_name: str, ticket: str) -> Dict[str, Any]:
  if not BUCKET_RE.match(bucket):
    raise HTTPException(status_code=400, detail="Invalid GCS bucket name")
  if not OBJECT_RE.match(object_name) or ".." in object_name.split("/"):
    raise HTTPException(status_code=400, detail="Invalid GCS object name")
  _, patch_path = _resolve_patch_file(ticket)
  content = (
      patch_path.read_bytes()
      if patch_path.is_file()
      else f"# Patch artifact for {ticket} ({_ensure_boot_id()})\n".encode("utf-8")
  )
  q_name = urllib.parse.quote(object_name, safe="")
  url = f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o?uploadType=media&name={q_name}"
  req = urllib.request.Request(
      url,
      data=content,
      headers={
          "Content-Type": "text/plain; charset=utf-8",
          # Placeholder replaced by atenet-egress via RFC 8693 STS tokenExchange.
          "Authorization": "Bearer injected-by-atenet",
      },
      method="POST",
  )
  ctx = _build_egress_ssl_context()
  gcs_status = 0
  err_msg = None
  gcs_generation = None
  try:
    with urllib.request.urlopen(req, timeout=20.0, context=ctx) as resp:
      gcs_status = int(resp.status)
      raw = resp.read().decode("utf-8", errors="replace")
      try:
        doc = json.loads(raw)
        gcs_generation = doc.get("generation")
      except json.JSONDecodeError:
        pass
  except urllib.error.HTTPError as exc:
    gcs_status = int(exc.code)
    print(
        json.dumps({
            "event": "gcs_upload_http_error",
            "status": gcs_status,
            "bucket": bucket,
            "object_name": object_name,
        }),
        file=sys.stdout,
        flush=True,
    )
    if gcs_status == 403:
      err_msg = "GCP IAM permission denied for this Actor principal (HTTP 403)"
    else:
      err_msg = f"GCS upload rejected (HTTP {gcs_status})"
  except Exception as exc:
    print(
        json.dumps({
            "event": "gcs_upload_error",
            "error_type": type(exc).__name__,
            "detail": str(exc)[:300],
        }),
        file=sys.stdout,
        flush=True,
    )
    err_msg = "GCS upload request failed"

  result = {
      "ok": 200 <= gcs_status < 300,
      "gcs_status": gcs_status,
      "bucket": bucket,
      "object_name": object_name,
      "size_bytes": len(content),
      "generation": gcs_generation,
      "error": err_msg,
      "eviction_pending": runtime_state["eviction_pending"],
  }
  runtime_state["last_gcs_upload"] = result
  return result


@app.post("/solve")
async def solve(req: SolveRequest):
  """Run failing test in test-runner, patch module in /workspace/repo, re-verify tests."""
  boot_id = _ensure_boot_id()
  ensure_repo_seeded()
  mod = req.module.strip().lower()
  if mod not in MODULE_FIXES:
    raise HTTPException(status_code=400, detail="Unsupported module. Choose billing, tax, or discount.")
  patch_name, patch_file = _resolve_patch_file(req.ticket)

  spec = MODULE_FIXES[mod]
  target_file = REPO_DIR / spec["file"]
  original_src = target_file.read_text(encoding="utf-8")

  # Step 1: Execute unit tests inside the isolated test-runner sidecar before patching.
  before_code, before_res = _http_json(
      f"{TEST_RUNNER_URL}/run-tests",
      method="POST",
      payload={"module": mod},
      timeout=20.0,
  )
  tests_before = bool(before_res.get("passed")) if before_code == 200 else False

  # Step 2: Apply deterministic patch (idempotent if already fixed).
  patched_src = original_src
  if spec["old"] in original_src:
    patched_src = original_src.replace(spec["old"], spec["new"], 1)
    target_file.write_text(patched_src, encoding="utf-8")

  diff_text = "".join(
      difflib.unified_diff(
          original_src.splitlines(keepends=True),
          patched_src.splitlines(keepends=True),
          fromfile=f"a/{spec['file']}",
          tofile=f"b/{spec['file']}",
      )
  )
  if not diff_text:
    diff_text = f"# {req.ticket}: {spec['file']} already patched and verified.\n"

  patch_file.write_text(diff_text, encoding="utf-8")
  patch_sha = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()[:16]

  # Step 3: Re-run unit tests inside test-runner sidecar to confirm fix passes.
  after_code, after_res = _http_json(
      f"{TEST_RUNNER_URL}/run-tests",
      method="POST",
      payload={"module": mod},
      timeout=20.0,
  )
  tests_after = bool(after_res.get("passed")) if after_code == 200 else False

  kinfo = detect_kernel_info()
  summary: Dict[str, Any] = {
      "app_version": APP_VERSION,
      "boot_id": boot_id,
      "ticket": req.ticket,
      "module": mod,
      "file": spec["file"],
      "patch_file": f"repo/{patch_name}",
      "patch_sha": patch_sha,
      "tests_before": tests_before,
      "tests_after": tests_after,
      "tests_passed": tests_after,
      "runner_stdout": str(after_res.get("stdout", ""))[-400:],
      "kernel_release": kinfo["kernel_release"],
      "runtime_hint": kinfo["runtime_hint"],
      "eviction_pending": runtime_state["eviction_pending"],
  }

  if req.submit_pr:
    pr_res = _do_submit_pr(req.ticket)
    summary["pr_sub"] = pr_res.get("pr_sub")
    summary["jwt_kid"] = pr_res.get("jwt_kid")
    summary["pr_status"] = pr_res.get("status")

  if req.upload_gcs and req.bucket:
    gcs_res = _do_upload_gcs(req.bucket, f"patches/{patch_name}", req.ticket)
    summary["gcs_status"] = gcs_res.get("gcs_status")

  runtime_state["solved_tickets"][req.ticket] = {
      "module": mod,
      "patch_sha": patch_sha,
      "tests_passed": tests_after,
  }
  return summary


@app.post("/oom-test")
async def oom_test(req: OomTestRequest):
  """Trigger a controlled memory bomb inside the test-runner sidecar container."""
  boot_id = _ensure_boot_id()
  kinfo = detect_kernel_info()
  status, runner_res = _http_json(
      f"{TEST_RUNNER_URL}/memory-bomb",
      method="POST",
      payload={"allocate_mb": req.allocate_mb},
      timeout=30.0,
  )
  # If the sidecar's PID 1 itself got OOM-killed (connection dropped) OR its child
  # subprocess was SIGKILLed (-9 / oom_killed=true), agent PID 1 still survived!
  sidecar_dropped = status == 0
  child_oom = bool(runner_res.get("oom_killed")) or runner_res.get("child_returncode") == -9
  oom_isolated = child_oom or sidecar_dropped

  result = {
      "app_version": APP_VERSION,
      "boot_id": boot_id,
      "agent_pid": os.getpid(),
      "agent_survived": True,
      "agent_cgroup_memory_max_bytes": read_cgroup_memory_max(),
      "kernel_release": kinfo["kernel_release"],
      "runtime_hint": kinfo["runtime_hint"],
      "allocate_mb": req.allocate_mb,
      "oom_isolated": oom_isolated,
      "sidecar_http_status": status,
      "test_runner_result": runner_res,
      "eviction_pending": runtime_state["eviction_pending"],
  }
  runtime_state["last_oom_test"] = result
  return result


@app.post("/submit-pr")
async def submit_pr(req: SubmitPrRequest):
  """Submit a patch to in-cluster pr-gate using atenet-egress injected Actor JWT."""
  _ensure_boot_id()
  res = _do_submit_pr(req.ticket)
  if not res["ok"]:
    code = res["status"] if 400 <= res["status"] < 600 else 502
    raise HTTPException(status_code=code, detail=res)
  return res


@app.post("/upload-gcs")
async def upload_gcs(req: UploadGcsRequest):
  """Upload a patch to GCS via atenet-egress RFC 8693 STS Workload Identity Federation."""
  _ensure_boot_id()
  res = _do_upload_gcs(req.bucket, req.object_name, req.ticket)
  if not res["ok"]:
    code = res["gcs_status"] if 400 <= res["gcs_status"] < 600 else 502
    raise HTTPException(status_code=code, detail=res)
  return res


if __name__ == "__main__":
  config = uvicorn.Config(app, host="0.0.0.0", port=80, log_level="info")
  SubstrateServer(config).run()
