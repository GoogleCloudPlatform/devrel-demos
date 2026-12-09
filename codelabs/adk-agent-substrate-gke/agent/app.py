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

import os
import uuid
from fastapi import FastAPI, HTTPException
from google.adk import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel

from agent import WORKSPACE_DIR, root_agent

BOOT_ID = str(uuid.uuid4())[:8]
APP_NAME = "research_notes_agent"
DEFAULT_USER_ID = "owner"
DEFAULT_SESSION_ID = "primary"

session_service = InMemorySessionService()
runner = Runner(
    app_name=APP_NAME,
    agent=root_agent,
    session_service=session_service,
    auto_create_session=True,
)
turns_in_ram = 0

app = FastAPI(title="Stateful ADK Agent on Agent Substrate")


class ChatRequest(BaseModel):
  message: str


@app.get("/readyz")
async def readyz():
  return {"status": "ready", "boot_id": BOOT_ID}


@app.get("/state")
async def get_state():
  files = []
  if WORKSPACE_DIR.exists():
    files = sorted(
        str(p.relative_to(WORKSPACE_DIR))
        for p in WORKSPACE_DIR.rglob("*")
        if p.is_file()
    )
  notes_preview = ""
  notes_path = WORKSPACE_DIR / "notes.md"
  if notes_path.exists():
    notes_preview = notes_path.read_text(encoding="utf-8")[:400]

  has_real_creds = bool(
      os.environ.get("GOOGLE_API_KEY")
      or os.environ.get("GEMINI_API_KEY")
      or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
  )
  return {
      "boot_id": BOOT_ID,
      "turns_in_ram": turns_in_ram,
      "workspace_files": files,
      "notes_preview": notes_preview,
      "has_real_credentials": has_real_creds,
  }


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
      "boot_id": BOOT_ID,
      "turns_in_ram": turns_in_ram,
      "reply": "".join(reply_chunks).strip(),
  }
