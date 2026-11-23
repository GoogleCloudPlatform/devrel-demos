# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""One GKE Agent Sandbox per agent session, through the sandbox router.

All calls to the k8s-agent-sandbox client live here. A session's first
run_program claims a sandbox from the `code-runner` warm pool; later runs in
the session reuse it. The claim carries a shutdown time, so the controller
deletes it even if the session is never closed.

The stock python-runtime image runs each command with `/bin/sh -c` in its
base directory. Each run is a directory with the program and a bridge.json
that holds the run's bridge URL and token.
The command deletes the directory when the program exits.
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import hashlib
import json
import logging
import shlex
from typing import Any

from ..config import Settings

logger = logging.getLogger(__name__)


@dataclasses.dataclass
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


@dataclasses.dataclass
class SessionSandbox:
    sandbox: Any  # k8s_agent_sandbox AsyncSandbox, or a test fake with the same surface
    claim_name: str
    stubs_digest: str | None = None
    lock: asyncio.Lock = dataclasses.field(default_factory=asyncio.Lock)


def session_label(session_id: str) -> str:
    """A label value for the session (label values are short and limited to [A-Za-z0-9_.-])."""
    return hashlib.sha256(session_id.encode()).hexdigest()[:16]


class SessionSandboxes:
    """Claims, reuses and releases one sandbox per session."""

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client
        self._by_session: collections.OrderedDict[str, SessionSandbox] = collections.OrderedDict()
        self._locks: dict[str, asyncio.Lock] = collections.defaultdict(asyncio.Lock)

    def _get_client(self) -> Any:
        if self._client is None:
            from k8s_agent_sandbox import AsyncSandboxClient  # pylint: disable=import-outside-toplevel
            from k8s_agent_sandbox.models import SandboxDirectConnectionConfig  # pylint: disable=import-outside-toplevel

            self._client = AsyncSandboxClient(
                connection_config=SandboxDirectConnectionConfig(api_url=self._settings.sandbox_router_url),
                cleanup=True,
            )
        return self._client

    async def for_session(self, session_id: str) -> SessionSandbox:
        async with self._locks[session_id]:
            existing = self._by_session.get(session_id)
            if existing is not None and getattr(existing.sandbox, "is_active", True):
                self._by_session.move_to_end(session_id)
                return existing
            sandbox = await self._get_client().create_sandbox(
                self._settings.sandbox_warmpool,
                namespace=self._settings.sandbox_namespace,
                sandbox_ready_timeout=self._settings.sandbox_ready_timeout_s,
                labels={"app.kubernetes.io/managed-by": "sre-agent", "mcp-v2/session": session_label(session_id)},
                shutdown_after_seconds=self._settings.sandbox_claim_ttl_s,
            )
            claim = getattr(sandbox, "claim_name", "") or ""
            logger.info("claimed sandbox %s for a session", claim)
            entry = SessionSandbox(sandbox=sandbox, claim_name=claim)
            self._by_session[session_id] = entry
            return entry

    async def release(self, session_id: str) -> None:
        entry = self._by_session.pop(session_id, None)
        self._locks.pop(session_id, None)
        if entry is not None:
            await self._get_client().delete_sandbox(entry.claim_name, namespace=self._settings.sandbox_namespace)

    async def close(self) -> None:
        for session_id in list(self._by_session):
            try:
                await self.release(session_id)
            except Exception as e:  # pylint: disable=broad-exception-caught
                logger.warning("releasing a sandbox failed: %s", e)
        if self._client is not None and hasattr(self._client, "close"):
            await self._client.close()

    @property
    def sessions(self) -> int:
        return len(self._by_session)


async def ensure_files(entry: SessionSandbox, digest: str, files: dict[str, str]) -> bool:
    """Writes the stub package unless this sandbox already has that version. True if written."""
    async with entry.lock:
        if entry.stubs_digest == digest:
            return False
        for path, content in files.items():
            await entry.sandbox.files.write(path, content)
        entry.stubs_digest = digest
        return True


def run_command(run_id: str, *, timeout_s: int) -> str:
    """The shell command that runs one program and removes its directory afterwards.

    The runtime's working directory is the sandbox base directory, where the
    `tools` package lives; PYTHONPATH points the program at it.
    """
    run_dir = shlex.quote(f"runs/{run_id}")
    return (
        f"cd {run_dir} && PYTHONPATH=../.. timeout -s KILL {int(timeout_s)} python3 -u main.py; "
        f"status=$?; cd ../.. && rm -rf {run_dir}; exit $status"
    )


async def run_program(
    entry: SessionSandbox,
    *,
    run_id: str,
    code: str,
    bridge_url: str,
    token: str,
    timeout_s: int,
) -> ExecResult:
    """Writes the program and its bridge settings, then runs it."""
    await entry.sandbox.files.write(f"runs/{run_id}/main.py", code)
    await entry.sandbox.files.write(f"runs/{run_id}/bridge.json", json.dumps({"url": bridge_url, "token": token}))
    result = await entry.sandbox.commands.run(
        run_command(run_id, timeout_s=timeout_s),
        timeout=timeout_s + 30,
        command_timeout=timeout_s + 10,
    )
    return ExecResult(
        exit_code=int(getattr(result, "exit_code", -1)),
        stdout=getattr(result, "stdout", "") or "",
        stderr=getattr(result, "stderr", "") or "",
        timed_out=bool(getattr(result, "timed_out", False)) or getattr(result, "exit_code", 0) in (124, 137),
    )
