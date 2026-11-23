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

"""Code mode: a tool index, typed stubs and run_program.

The model sees a one-line index of the read tools in its instruction, asks for
typed stubs of the tools it needs with get_tool_stubs, and writes one Python
program for run_program. The program runs in the session's sandbox and calls
the tools through the bridge; only what it prints comes back to the model.
"""

from __future__ import annotations

import collections
import hashlib
import logging
import pathlib
from typing import Any

from google.adk.tools import FunctionTool
from google.adk.tools.tool_context import ToolContext

from .. import telemetry
from ..config import Settings
from ..servers import ServerHub
from ..servers import tool_json
from . import sandbox as sandbox_mod
from . import stubgen
from .bridge import Bridge
from .bridge import RunStats

logger = logging.getLogger(__name__)

RUNTIME_SOURCE = (pathlib.Path(__file__).parent / "runtime" / "_bridge.py").read_text(encoding="utf-8")

# How many sessions' bridge totals CodeMode keeps (oldest first out).
SESSION_STATS_LIMIT = 256

STUB_PREAMBLE = (
    "# Import the modules you need, for example: from tools import fleet, gke\n"
    "# Helpers: from tools import parallel, ToolError\n"
    "#   parallel(lambda: a(...), lambda: b(...)) runs independent calls at the same time.\n"
    "#   A failed call raises ToolError(server, tool, message). parallel(..., return_exceptions=True)\n"
    "#   puts the ToolError in that call's place instead, and keeps the other results."
)


def clip(text: str, limit: int) -> str:
    data = text.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return text
    kept = data[:limit].decode("utf-8", errors="ignore")
    return kept + f"\n... [{len(data) - limit} more bytes clipped; print less]"


def tail(text: str, limit: int) -> str:
    data = text.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return text
    return "[...]\n" + data[-limit:].decode("utf-8", errors="ignore")


class CodeMode:
    """Stubs, bridge runs and sandboxes for code-mode sessions."""

    def __init__(self, settings: Settings, hub: ServerHub, bridge: Bridge,
                 sandboxes: sandbox_mod.SessionSandboxes) -> None:
        self.settings = settings
        self.hub = hub
        self.bridge = bridge
        self.sandboxes = sandboxes
        self._bundles: dict[str, stubgen.StubBundle] = {}
        self._session_stats: collections.OrderedDict[str, RunStats] = collections.OrderedDict()

    def _add_session_stats(self, session_id: str, stats: RunStats) -> None:
        total = self._session_stats.get(session_id)
        if total is None:
            total = self._session_stats[session_id] = RunStats()
        else:
            self._session_stats.move_to_end(session_id)
        total.calls += stats.calls
        total.errors += stats.errors
        total.rejections += stats.rejections
        total.bytes_returned += stats.bytes_returned
        total.by_tool.update(stats.by_tool)
        while len(self._session_stats) > SESSION_STATS_LIMIT:
            self._session_stats.popitem(last=False)

    def take_session_stats(self, session_id: str) -> dict[str, Any]:
        """What the bridge did for one session's programs, summed over its runs; forgets the session."""
        return (self._session_stats.pop(session_id, None) or RunStats()).as_dict()

    async def bundle(self, session_id: str) -> tuple[stubgen.StubBundle, dict[str, str]]:
        """The stub package for the current tool listings, built once per listing version."""
        listings, errors = await self.hub.catalog.listings(session_id)
        key = stubgen.GENERATOR_VERSION + "|" + "|".join(f"{n}:{listings[n].digest}" for n in sorted(listings))
        digest = hashlib.sha256(key.encode()).hexdigest()[:16]
        bundle = self._bundles.get(digest)
        if bundle is None:
            spec_of = self.hub.spec
            bundle = stubgen.build_bundle(
                {n: (spec_of(n).title, spec_of(n).rows, [tool_json(t) for t in listings[n].tools]) for n in listings},
                digest,
            )
            self._bundles = {digest: bundle}  # keep only the newest
        return bundle, errors

    async def index_text(self, session_id: str) -> str:
        bundle, errors = await self.bundle(session_id)
        lines = bundle.index()
        for server, err in sorted(errors.items()):
            lines.append(f"({server}: unavailable right now: {err[:120]})")
        return "\n".join(lines)

    async def get_tool_stubs(self, names: list[str], session_id: str) -> dict[str, Any]:
        bundle, _ = await self.bundle(session_id)
        by_module: dict[str, list[str]] = {}
        unknown = []
        for name in names:
            found = bundle.find(name.strip())
            if found is None:
                unknown.append(name)
                continue
            mod, tool = found
            if tool not in by_module.setdefault(mod.server, []):
                by_module[mod.server].append(tool)
        parts = [STUB_PREAMBLE]
        for server, tools in by_module.items():
            mod = bundle.modules[server]
            deps: set[str] = set()
            for t in tools:
                deps |= mod.tools[t].deps
            body = mod.class_sources(deps) + [mod.tools[t].source for t in tools]
            parts.append(f"# ---- module tools.{server}\n" + "\n\n".join(body))
        out: dict[str, Any] = {"stubs": "\n\n\n".join(parts)}
        if unknown:
            out["unknown"] = unknown
            out["hint"] = "Use names from the tool index, as server.tool."
        return out

    async def run_program(self, code: str, session_id: str) -> dict[str, Any]:
        s = self.settings
        if not s.bridge_url:
            return {"error": "code mode is not available: the bridge URL is not set (BRIDGE_URL or POD_IP)"}
        with telemetry.tracer().start_as_current_span("run_program") as span:
            try:
                bundle, _ = await self.bundle(session_id)
                entry = await self.sandboxes.for_session(session_id)
                await sandbox_mod.ensure_files(entry, bundle.digest, bundle.files(RUNTIME_SOURCE))
            except Exception as e:  # pylint: disable=broad-exception-caught
                logger.warning("preparing the sandbox failed: %s", e)
                return {"error": f"the sandbox is not available: {type(e).__name__}: {e}"}

            run, token = self.bridge.open_run(
                self.hub.read_allowlist(),
                budget=s.run_call_budget,
                ttl_s=s.run_timeout_s + 15,
                span_context=span.get_span_context(),
            )
            span.set_attribute("sre_agent.run_id", run.id)
            try:
                result = await sandbox_mod.run_program(
                    entry, run_id=run.id, code=code, bridge_url=s.bridge_url, token=token,
                    timeout_s=s.run_timeout_s,
                )
            except Exception as e:  # pylint: disable=broad-exception-caught
                logger.warning("running the program failed: %s", e)
                return {"error": f"running the program failed: {type(e).__name__}: {e}", "tool_calls": run.stats.calls}
            finally:
                # The token stops working as soon as the program ends, whatever happened.
                stats = self.bridge.close_run(run)
                self._add_session_stats(session_id, stats)
            span.set_attribute("sre_agent.tool_calls", stats.calls)
            span.set_attribute("sre_agent.exit_code", result.exit_code)
        out: dict[str, Any] = {
            "exit_code": result.exit_code,
            "stdout": clip(result.stdout, s.stdout_limit),
            "stderr_tail": tail(result.stderr, s.stderr_tail),
            "tool_calls": stats.calls,
            "tool_errors": stats.errors,
            "refused_calls": stats.rejections,
        }
        if result.timed_out:
            out["timed_out"] = True
        return out


def _session_id(tool_context: ToolContext) -> str:
    return tool_context.session.id


def make_tools(code_mode: CodeMode) -> list[FunctionTool]:
    """The two code-mode tools, as ADK function tools."""

    async def get_tool_stubs(names: list[str], tool_context: ToolContext) -> dict[str, Any]:
        """Returns typed Python stubs for read tools, to use in run_program.

        Args:
          names: Tools from the index, as "server.tool" (for example "fleet.get_service_health").
            Ask for every tool your program needs in one call.
        """
        return await code_mode.get_tool_stubs(names, _session_id(tool_context))

    async def run_program(code: str, tool_context: ToolContext) -> dict[str, Any]:
        """Runs a Python program in an isolated sandbox and returns what it printed.

        The program imports the typed read tools (for example: from tools import fleet,
        gke) and calls them like functions; each call goes through the agent, with a
        budget of 200 calls and a 90-second limit per run. Filter and join the data in
        the program and print one compact JSON object with what you need: only stdout
        comes back, clipped at 8 KB. Programs can only read; changes go through
        create_change_plan and apply_change_plan.

        Args:
          code: A complete Python 3 program.
        """
        return await code_mode.run_program(code, _session_id(tool_context))

    return [FunctionTool(get_tool_stubs), FunctionTool(run_program)]
