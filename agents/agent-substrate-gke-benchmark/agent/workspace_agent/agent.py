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

"""Canonical Google ADK LlmAgent with stateful workspace file and Python tools.

Designed to demonstrate both:
1. In-memory conversational state (ADK InMemorySessionService + runtime counters),
   which is lost on Pod deletion in standard Kubernetes but preserved across
   SNAPSHOT_FIDELITY_MEMORY suspend/resume in Agent Substrate.
2. Durable filesystem state under WORKSPACE_DIR (/workspace), which maps from an
   RWO PVC in standard Kubernetes to a durableDir (or Filestore Agent Volume) in
   Agent Substrate and survives container image upgrades (SNAPSHOT_FIDELITY_VOLUMES).
3. Untrusted code execution (run_python_snippet), motivating gVisor / microVM
   kernel isolation and default-deny L7/SNI egress.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from google.adk.agents import Agent
from google.adk.apps import App
from google.adk.models.google_llm import Gemini
from google.oauth2.credentials import Credentials

WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR", "/workspace")).resolve()
DEFAULT_MODEL = os.environ.get("ADK_MODEL", "gemini-3.5-flash-lite")


class _PlaceholderEgressCredentials(Credentials):
    """Non-expiring placeholder Credentials for keyless Agent Substrate Actors.

    Unlike AnonymousCredentials() — which raises InvalidOperation when
    google-genai calls refresh() on the first request — this satisfies
    google-genai's token check without touching ADC/metadata and emits
    'Authorization: Bearer placeholder-actor-jwt', which atenet-egress replaces
    with a Substrate-minted Actor JWT on the wire.
    """

    def __init__(self, token: str = "placeholder-actor-jwt") -> None:
        super().__init__(token=token)

    @property
    def valid(self) -> bool:
        return True

    @property
    def expired(self) -> bool:
        return False

    def refresh(self, request) -> None:
        return None


def build_model() -> str | Gemini:
    """Builds the ADK model configuration for either Standard K8s or Agent Substrate.

    - Standard K8s (BEFORE): GENAI_PROXY_BASE_URL is unset. Returns the model
      name string so ADK / google-genai uses standard GKE Workload Identity ADC
      (GOOGLE_GENAI_USE_ENTERPRISE=true + GOOGLE_CLOUD_PROJECT + GOOGLE_CLOUD_LOCATION).
    - Agent Substrate (AFTER): GENAI_PROXY_BASE_URL points at the always-on
      gateway's /genai proxy. Uses _PlaceholderEgressCredentials so the Actor
      NEVER attempts ADC/metadata calls and emits a placeholder Bearer header
      that atenet-egress replaces with a Substrate-minted Actor JWT.
    """
    proxy_base_url = os.environ.get("GENAI_PROXY_BASE_URL", "").strip()
    if not proxy_base_url:
        return DEFAULT_MODEL

    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "global").strip()
    return Gemini(
        model=DEFAULT_MODEL,
        base_url=proxy_base_url,
        client_kwargs={
            "enterprise": True,
            "project": project,
            "location": location,
            "credentials": _PlaceholderEgressCredentials(),
        },
    )


def _safe_path(relative_path: str) -> Path:
    """Resolve a path strictly inside WORKSPACE_DIR to prevent traversal."""
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    candidate = (WORKSPACE_DIR / relative_path).resolve()
    try:
        candidate.relative_to(WORKSPACE_DIR)
    except ValueError as exc:
        raise ValueError(f"path escapes workspace: {relative_path}") from exc
    return candidate


def list_workspace_files() -> dict:
    """Lists all files currently stored in the agent's /workspace directory."""
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(
        str(p.relative_to(WORKSPACE_DIR))
        for p in WORKSPACE_DIR.rglob("*")
        if p.is_file()
    )
    return {"workspace": str(WORKSPACE_DIR), "files": files}


def read_workspace_file(path: str) -> dict:
    """Reads a UTF-8 text file relative to /workspace (capped at 64 KiB)."""
    target = _safe_path(path)
    if not target.is_file():
        return {"status": "not_found", "path": path}
    try:
        with target.open("r", encoding="utf-8") as fh:
            content = fh.read(65536)
    except UnicodeDecodeError:
        return {"status": "binary_or_invalid_utf8", "path": path}
    return {"status": "ok", "path": path, "content": content}


def write_workspace_file(path: str, content: str) -> dict:
    """Writes UTF-8 text content to a file relative to /workspace."""
    target = _safe_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"status": "ok", "path": path, "bytes_written": len(content.encode("utf-8"))}


def run_python_snippet(code: str) -> dict:
    """Runs a short Python snippet inside WORKSPACE_DIR with a 10-second timeout."""
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(WORKSPACE_DIR),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return {
            "returncode": proc.returncode,
            "stdout": proc.stdout[:4096],
            "stderr": proc.stderr[:4096],
        }
    except subprocess.TimeoutExpired as exc:
        out = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        err = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        return {
            "returncode": -1,
            "stdout": out[:4096],
            "stderr": f"TimeoutExpired: Snippet exceeded 10-second limit\n{err[:4096]}",
        }


root_agent = Agent(
    name="workspace_assistant",
    model=build_model(),
    description="Stateful workspace coding and notes assistant with file and Python tools.",
    instruction=(
        "You are a concise engineering workspace assistant. "
        "Use list_workspace_files, read_workspace_file, write_workspace_file, and "
        "run_python_snippet to inspect, create, and verify files in /workspace. "
        "Remember facts from earlier turns in the session."
    ),
    tools=[
        list_workspace_files,
        read_workspace_file,
        write_workspace_file,
        run_python_snippet,
    ],
)

app = App(name="workspace_agent", root_agent=root_agent)
