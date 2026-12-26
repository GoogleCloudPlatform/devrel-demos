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

"""Eviction-safe triage-bot v2 server with deterministic POST /triage benchmark endpoint."""

import hashlib
import json
import os
import signal
import sys
import time
import uuid

from fastapi import FastAPI, HTTPException, Query
from google.adk import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field
import uvicorn

from agent import (
    PATCH_FILE,
    WORKSPACE_DIR,
    check_external_url,
    ensure_repo_seeded,
    root_agent,
    run_repo_check,
    save_triage_artifact,
)

APP_VERSION = os.environ.get("APP_VERSION", "v2")
APP_NAME = "code_triage_assistant"
DEFAULT_USER_ID = "engineer"
DEFAULT_SESSION_ID = "primary"

ensure_repo_seeded()

session_service = InMemorySessionService()
runner = Runner(
    app_name=APP_NAME,
    agent=root_agent,
    session_service=session_service,
    auto_create_session=True,
)

# Lazily initialized per-Actor identity (Golden Snapshot clone determinism rule:
# never generate unique per-tenant IDs before wakeupProbe succeeds!).
runtime_state = {
    "boot_id": None,
    "turns_in_ram": 0,
    "triage_runs_in_ram": 0,
    "ram_scratch_kb": 0,
    "eviction_pending": False,
    "sigterm_received_at": None,
}
_ram_history: list[str] = []

app = FastAPI(title=f"Code Triage Assistant ({APP_VERSION})")


def _ensure_actor_boot_id() -> str:
  if runtime_state["boot_id"] is None:
    runtime_state["boot_id"] = str(uuid.uuid4())[:8]
  return runtime_state["boot_id"]


def mark_eviction_pending() -> None:
  """Record SIGTERM without exiting PID 1 so the gateway triggers --mode=sync suspend."""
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
  """Override uvicorn.Server.handle_exit (uvicorn >= 0.29) to stay alive on SIGTERM."""

  def handle_exit(self, sig: int, frame) -> None:
    if sig == signal.SIGTERM:
      mark_eviction_pending()
      return
    super().handle_exit(sig, frame)


class ChatRequest(BaseModel):
  message: str


class TriageRequest(BaseModel):
  case_id: str = Field(default="INC-2026-SCALE", max_length=64)
  work_ms: int = Field(default=60, ge=0, le=2000)


@app.get("/readyz")
async def readyz():
  return {
      "status": "ready",
      "app_version": APP_VERSION,
  }


@app.get("/state")
async def get_state():
  boot_id = _ensure_actor_boot_id()
  ensure_repo_seeded()
  files = sorted(
      str(p.relative_to(WORKSPACE_DIR))
      for p in WORKSPACE_DIR.rglob("*")
      if p.is_file()
      and not p.name.startswith(".")
      and "__pycache__" not in p.parts
      and p.suffix != ".pyc"
  )
  patch_preview = ""
  if PATCH_FILE.exists():
    patch_preview = PATCH_FILE.read_text(encoding="utf-8", errors="replace")[:400]

  has_real_creds = bool(
      os.environ.get("GOOGLE_API_KEY")
      or os.environ.get("GEMINI_API_KEY")
      or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
  )
  return {
      "app_version": APP_VERSION,
      "boot_id": boot_id,
      "turns_in_ram": runtime_state["turns_in_ram"],
      "triage_runs_in_ram": runtime_state["triage_runs_in_ram"],
      "eviction_pending": runtime_state["eviction_pending"],
      "sigterm_received_at": runtime_state["sigterm_received_at"],
      "workspace_files": files,
      "patch_preview": patch_preview,
      "has_real_credentials": has_real_creds,
  }


@app.get("/probe")
async def probe_egress(
    url: str = Query(default="https://api.github.com/zen"),
):
  result = check_external_url(url)
  if not result["ok"]:
    status_code = 400 if result.get("status") == 400 else 502
    raise HTTPException(status_code=status_code, detail=result)
  return {"app_version": APP_VERSION, **result}


@app.post("/triage")
async def triage(req: TriageRequest):
  """Deterministic sandbox triage run for clean infrastructure benchmarking."""
  boot_id = _ensure_actor_boot_id()
  t0 = time.monotonic()
  check = run_repo_check()

  # Simulate bounded in-memory analysis context (~256 KB capped at 8 MB) plus
  # a small durable artifact update in /workspace/repo so snapshots carry real state.
  digest = hashlib.sha256(
      f"{boot_id}:{req.case_id}:{runtime_state['triage_runs_in_ram']}".encode()
  ).hexdigest()
  if len(_ram_history) < 32:
    _ram_history.append(digest * 4096)  # ~256 KB per run, bounded
  runtime_state["triage_runs_in_ram"] += 1
  runtime_state["ram_scratch_kb"] = len(_ram_history) * 256

  save_triage_artifact(
      "triage-notes.md",
      f"# Case {req.case_id}\n- boot_id: {boot_id}\n- run: {runtime_state['triage_runs_in_ram']}\n- check_passed: {check.get('passed')}\n",
  )

  elapsed_ms = (time.monotonic() - t0) * 1000.0
  remaining_ms = req.work_ms - elapsed_ms
  if remaining_ms > 0:
    time.sleep(remaining_ms / 1000.0)

  return {
      "app_version": APP_VERSION,
      "boot_id": boot_id,
      "case_id": req.case_id,
      "triage_runs_in_ram": runtime_state["triage_runs_in_ram"],
      "check_passed": bool(check.get("passed")),
      "eviction_pending": runtime_state["eviction_pending"],
      "handler_ms": round((time.monotonic() - t0) * 1000.0, 1),
  }


@app.post("/chat")
async def chat(req: ChatRequest):
  boot_id = _ensure_actor_boot_id()
  user_msg = types.Content(
      role="user",
      parts=[types.Part.from_text(text=req.message)],
  )
  reply_chunks = []
  try:
    async for event in runner.run_async(
        user_id=DEFAULT_USER_ID,
        session_id=DEFAULT_SESSION_ID,
        new_message=user_msg,
    ):
      content = getattr(event, "content", None)
      if content and content.parts:
        for part in content.parts:
          if getattr(part, "text", None):
            reply_chunks.append(part.text)
  except Exception as exc:
    raise HTTPException(
        status_code=502,
        detail=f"model call failed: {type(exc).__name__}: {exc}",
    ) from exc

  runtime_state["turns_in_ram"] += 1
  return {
      "app_version": APP_VERSION,
      "boot_id": boot_id,
      "turns_in_ram": runtime_state["turns_in_ram"],
      "eviction_pending": runtime_state["eviction_pending"],
      "reply": "".join(reply_chunks).strip(),
  }


if __name__ == "__main__":
  config = uvicorn.Config(app, host="0.0.0.0", port=80, log_level="info")
  SubstrateServer(config).run()
