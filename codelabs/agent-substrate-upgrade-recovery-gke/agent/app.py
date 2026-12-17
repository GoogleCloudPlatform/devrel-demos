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

import json
import os
import sys
import time
import uuid

from fastapi import FastAPI, HTTPException, Query
from google.adk import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel

from agent import (
    PATCH_FILE,
    REPO_DIR,
    WORKSPACE_DIR,
    check_external_url,
    ensure_repo_seeded,
    root_agent,
)

APP_VERSION = os.environ.get("APP_VERSION", "v1")
BOOT_ID = str(uuid.uuid4())[:8]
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
turns_in_ram = 0
eviction_state = {
    "eviction_pending": False,
    "sigterm_received_at": None,
}

app = FastAPI(title=f"Code Triage Assistant ({APP_VERSION})")


def mark_eviction_pending() -> None:
  """Record SIGTERM without exiting PID 1 so the harness can suspend within 30m."""
  eviction_state["eviction_pending"] = True
  eviction_state["sigterm_received_at"] = time.strftime(
      "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
  )
  marker = WORKSPACE_DIR / ".eviction-pending"
  try:
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(eviction_state), encoding="utf-8")
  except OSError:
    pass
  print(
      json.dumps({
          "event": "sigterm_received",
          "app_version": APP_VERSION,
          "boot_id": BOOT_ID,
          "eviction_pending": True,
          "action": "staying_alive_for_sync_suspend",
      }),
      file=sys.stdout,
      flush=True,
  )


class ChatRequest(BaseModel):
  message: str


@app.get("/readyz")
async def readyz():
  return {
      "status": "ready",
      "app_version": APP_VERSION,
      "boot_id": BOOT_ID,
  }


@app.get("/state")
async def get_state():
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
      "boot_id": BOOT_ID,
      "turns_in_ram": turns_in_ram,
      "eviction_pending": eviction_state["eviction_pending"],
      "sigterm_received_at": eviction_state["sigterm_received_at"],
      "workspace_files": files,
      "patch_preview": patch_preview,
      "has_real_credentials": has_real_creds,
  }


@app.get("/probe")
async def probe_egress(
    url: str = Query(default="https://api.github.com/zen"),
):
  """Deterministic outbound HTTPS probe to verify live EgressPolicy updates."""
  result = check_external_url(url)
  if not result["ok"]:
    status_code = 400 if result.get("status") == 400 else 502
    raise HTTPException(status_code=status_code, detail=result)
  return {"app_version": APP_VERSION, **result}


@app.post("/chat")
async def chat(req: ChatRequest):
  global turns_in_ram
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

  turns_in_ram += 1
  return {
      "app_version": APP_VERSION,
      "boot_id": BOOT_ID,
      "turns_in_ram": turns_in_ram,
      "eviction_pending": eviction_state["eviction_pending"],
      "reply": "".join(reply_chunks).strip(),
  }
