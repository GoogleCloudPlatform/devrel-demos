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

"""BEFORE: Standard Kubernetes 1-Pod-per-Agent FastAPI server for the ADK agent.

Characteristics intentionally representing a typical standard K8s deployment:
- Calls Gemini platform directly via GKE Workload Identity ADC (requires
  169.254.169.254 metadata server access and public HTTPS egress from the
  untrusted agent Pod).
- Eagerly generates BOOT_ID at process import time (safe for 1-Pod-per-session,
  broken if snapshotted into an Agent Substrate Golden Snapshot).
- Uses default uvicorn signal handling (exits on SIGTERM).
"""

from __future__ import annotations

import contextlib
import os
import resource
import time
import uuid
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel

from workspace_agent.agent import app as adk_app
from workspace_agent.agent import list_workspace_files

# Eagerly initialized at startup — fine for dedicated Pods, hazard under Golden Snapshots.
BOOT_ID = str(uuid.uuid4())
BENCH_ALLOC_MIB = int(os.environ.get("BENCH_ALLOC_MIB", "0") or "0")
_working_set_buf: bytearray | None = None

session_service = InMemorySessionService()
runner = Runner(app=adk_app, session_service=session_service)
in_memory_turns = 0

if os.environ.get("MOCK_LLM", "").lower() != "true":
    with contextlib.suppress(Exception):
        model = getattr(adk_app.root_agent, "canonical_model", None)
        _ = getattr(model, "api_client", None)

api = FastAPI(title="ADK Workspace Assistant (Standard K8s)")


def _current_rss_mib() -> float:
    try:
        with open("/proc/self/statm", encoding="utf-8") as fh:
            rss_pages = int(fh.read().split()[1])
        return round((rss_pages * os.sysconf("SC_PAGE_SIZE")) / (1024 * 1024), 2)
    except (OSError, IndexError, ValueError):
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)


def _ensure_working_set() -> None:
    """Optionally allocates resident RAM on the first turn to model realistic session state."""
    global _working_set_buf
    if BENCH_ALLOC_MIB > 0 and _working_set_buf is None:
        # Fill with non-zero bytes in C (fast, avoids zero-page deduplication).
        _working_set_buf = bytearray(b"\x5a") * (BENCH_ALLOC_MIB * 1024 * 1024)


class ChatRequest(BaseModel):
    user_id: str = "demo-user"
    session_id: str = "default-session"
    message: str


@api.get("/readyz")
async def readyz() -> dict[str, str]:
    return {"status": "ok", "mode": "standard-k8s"}


@api.get("/state")
async def state() -> dict[str, Any]:
    return {
        "mode": "standard-k8s",
        "boot_id": BOOT_ID,
        "instance_id": BOOT_ID,
        "in_memory_turns": in_memory_turns,
        "rss_mib": _current_rss_mib(),
        "genai_direct_adc": (
            os.environ.get("GOOGLE_GENAI_USE_ENTERPRISE", "").lower() == "true"
        ),
        "genai_project": os.environ.get("GOOGLE_CLOUD_PROJECT", ""),
        "genai_location": os.environ.get("GOOGLE_CLOUD_LOCATION", ""),
        "workspace": list_workspace_files(),
    }


@api.post("/chat")
async def chat(req: ChatRequest) -> dict[str, Any]:
    global in_memory_turns
    t0 = time.perf_counter()
    _ensure_working_set()
    workspace_before = list_workspace_files()

    if os.environ.get("MOCK_LLM", "").lower() == "true":
        in_memory_turns += 1
        return {
            "reply": f"[mock-k8s turn {in_memory_turns}] Echo: {req.message}",
            "boot_id": BOOT_ID,
            "instance_id": BOOT_ID,
            "in_memory_turns": in_memory_turns,
            "server_turn_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "rss_mib": _current_rss_mib(),
            "workspace_before": workspace_before,
            "workspace": list_workspace_files(),
        }

    session = await session_service.get_session(
        app_name=adk_app.name, user_id=req.user_id, session_id=req.session_id
    )
    if session is None:
        await session_service.create_session(
            app_name=adk_app.name, user_id=req.user_id, session_id=req.session_id
        )

    content = genai_types.Content(
        role="user", parts=[genai_types.Part.from_text(text=req.message)]
    )
    final_text = ""
    try:
        async for event in runner.run_async(
            user_id=req.user_id, session_id=req.session_id, new_message=content
        ):
            if event.is_final_response() and event.content and event.content.parts:
                final_text = "".join(p.text for p in event.content.parts if p.text)
    except genai_errors.APIError as exc:
        if getattr(exc, "code", None) == 429:
            raise HTTPException(
                status_code=429, detail="Gemini API rate limited (429)"
            ) from exc
        raise

    in_memory_turns += 1
    return {
        "reply": final_text,
        "boot_id": BOOT_ID,
        "instance_id": BOOT_ID,
        "in_memory_turns": in_memory_turns,
        "server_turn_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "rss_mib": _current_rss_mib(),
        "workspace_before": workspace_before,
        "workspace": list_workspace_files(),
    }


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run(api, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
