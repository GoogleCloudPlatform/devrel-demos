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
from pathlib import Path
from google.adk import Agent
from google.adk.models import Gemini
from google.oauth2.credentials import Credentials

WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR", "/workspace"))
NOTES_FILE = WORKSPACE_DIR / "notes.md"
PLACEHOLDER_CREDENTIALS = Credentials(
    token="placeholder-injected-by-atenet-egress"
)


def save_note(title: str, content: str) -> dict:
  """Append a titled research note to the durable /workspace/notes.md file."""
  WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
  entry = f"## {title}\n{content}\n\n"
  with NOTES_FILE.open("a", encoding="utf-8") as handle:
    handle.write(entry)
  return {"status": "saved", "path": str(NOTES_FILE), "bytes": len(entry)}


def read_notes() -> dict:
  """Read all saved notes from /workspace/notes.md."""
  if not NOTES_FILE.exists():
    return {"status": "empty", "content": ""}
  return {"status": "ok", "content": NOTES_FILE.read_text(encoding="utf-8")}


root_agent = Agent(
    name="research_notes_agent",
    model=Gemini(
        model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        client_kwargs={"credentials": PLACEHOLDER_CREDENTIALS},
    ),
    description="A stateful research assistant that remembers chats and saves notes.",
    instruction=(
        "You are a concise research assistant running inside an isolated "
        "Agent Substrate sandbox. Remember details from earlier turns in this "
        "session. Whenever the user asks you to record or save a note, call "
        "save_note. Whenever the user asks what notes exist on disk, call "
        "read_notes before answering."
    ),
    tools=[save_note, read_notes],
)
