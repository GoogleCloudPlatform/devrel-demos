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

import importlib.util
import os
from pathlib import Path
import shutil
import urllib.error
import urllib.parse
import urllib.request

from google.adk import Agent
from google.adk.models import Gemini
from google.oauth2.credentials import Credentials

WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR", "/workspace"))
REPO_DIR = WORKSPACE_DIR / "repo"
SEED_REPO_DIR = Path(__file__).resolve().parent / "seed_repo"
NOTES_FILE = REPO_DIR / "triage-notes.md"
PATCH_FILE = REPO_DIR / "fix.patch"

PLACEHOLDER_CREDENTIALS = Credentials(
    token="placeholder-injected-by-atenet-egress"
)
ALLOWED_PROBE_URLS = (
    "https://api.github.com/zen",
    "https://api.github.com/octocat",
)


def ensure_repo_seeded() -> Path:
  """Copy sample repo into durable /workspace/repo on first boot without overwriting user edits."""
  REPO_DIR.mkdir(parents=True, exist_ok=True)
  if SEED_REPO_DIR.exists():
    for src in SEED_REPO_DIR.iterdir():
      dst = REPO_DIR / src.name
      if src.is_file() and not dst.exists():
        shutil.copy2(src, dst)
  return REPO_DIR


def run_repo_check() -> dict:
  """Execute billing.py self-check inside /workspace/repo."""
  ensure_repo_seeded()
  target = REPO_DIR / "billing.py"
  spec = importlib.util.spec_from_file_location("triage_billing", target)
  if spec is None or spec.loader is None:
    return {"passed": False, "error": f"Unable to load {target}"}
  mod = importlib.util.module_from_spec(spec)
  try:
    spec.loader.exec_module(mod)
    return mod.run_self_check()
  except Exception as exc:
    return {
        "passed": False,
        "error": f"Error executing {target.name}: {type(exc).__name__}: {exc}",
    }


def save_triage_artifact(filename: str, content: str) -> dict:
  """Save a triage note or patch file under durable /workspace/repo."""
  ensure_repo_seeded()
  safe_name = Path(filename).name
  if not safe_name or safe_name in (".", ".."):
    return {"status": "error", "detail": "Invalid filename"}
  dest = REPO_DIR / safe_name
  dest.write_text(content, encoding="utf-8")
  return {"status": "saved", "path": str(dest), "bytes": len(content.encode("utf-8"))}


def read_workspace_files() -> dict:
  """List and preview files inside /workspace/repo."""
  ensure_repo_seeded()
  files = {}
  for path in sorted(REPO_DIR.rglob("*")):
    if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
      rel = str(path.relative_to(REPO_DIR))
      files[rel] = path.read_text(encoding="utf-8", errors="replace")[:800]
  return {"repo_dir": str(REPO_DIR), "files": files}


def check_external_url(url: str) -> dict:
  """Fetch an allowlisted HTTPS URL through atenet-egress to verify live EgressPolicy rules."""
  normalized = url.strip()
  parsed = urllib.parse.urlparse(normalized)
  if parsed.scheme.lower() != "https":
    return {
        "ok": False,
        "status": 400,
        "error": "Only HTTPS URLs are permitted.",
    }
  target_url = None
  for candidate in ALLOWED_PROBE_URLS:
    if normalized == candidate:
      target_url = candidate
      break
  if target_url is None:
    return {
        "ok": False,
        "status": 400,
        "error": (
            "URL is not in ALLOWED_PROBE_URLS ("
            + ", ".join(ALLOWED_PROBE_URLS)
            + ")."
        ),
    }
  req = urllib.request.Request(
      target_url, headers={"User-Agent": "triage-bot/v2"}
  )
  try:
    with urllib.request.urlopen(req, timeout=8) as resp:
      body = resp.read(200).decode("utf-8", errors="replace").strip()
      return {
          "ok": True,
          "status": resp.status,
          "url": target_url,
          "body": body,
      }
  except urllib.error.HTTPError as exc:
    return {"ok": False, "status": exc.code, "error": str(exc)}
  except Exception as exc:
    return {"ok": False, "status": 0, "error": f"{type(exc).__name__}: {exc}"}


def build_agent() -> Agent:
  app_version = os.environ.get("APP_VERSION", "v1")
  tools = [run_repo_check, save_triage_artifact, read_workspace_files]
  extra_instruction = ""
  if app_version != "v1":
    tools.append(check_external_url)
    extra_instruction = (
        " You also have check_external_url to verify external HTTPS endpoints"
        " allowed by the actor's EgressPolicy."
    )
  return Agent(
      name="code_triage_assistant",
      model=Gemini(
          model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
          client_kwargs={"credentials": PLACEHOLDER_CREDENTIALS},
      ),
      description="A stateful code triage assistant running inside Agent Substrate.",
      instruction=(
          f"You are triage-bot ({app_version}), a concise code triage assistant"
          " inside an isolated Agent Substrate sandbox. Remember details from"
          " earlier turns in this session. Use run_repo_check to inspect"
          " billing.py failures, save_triage_artifact to save fix.patch or"
          " triage-notes.md under /workspace/repo, and read_workspace_files"
          " before answering questions about files on disk."
          + extra_instruction
      ),
      tools=tools,
  )


root_agent = build_agent()
