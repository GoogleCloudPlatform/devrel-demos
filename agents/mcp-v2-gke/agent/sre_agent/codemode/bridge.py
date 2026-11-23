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

"""The tool bridge: how a code-mode program reaches MCP tools.

The program in the sandbox holds no credentials. It sends
`POST /call {server, tool, args}` with a run token to this bridge, which runs
in the agent process (port 9000). For each call the bridge checks:

1. the run token: minted by run_program for one run, unknown after the run
   ends or its deadline passes;
2. the read allowlist: the read tools of the six servers, nothing else (the
   write tools aren't on it, so a program can't change anything);
3. the call budget of the run (200 by default).

Then the agent makes the MCP call with its own identity, inside a child span
of the run, decodes the result (adapters.py) and returns JSON. Tokens are kept
only as SHA-256 hashes and never logged.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Awaitable
from collections.abc import Callable
from typing import Any

import uvicorn
from opentelemetry import trace
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import Response
from starlette.routing import Route

from .. import telemetry
from ..adapters import ToolCallError

logger = logging.getLogger(__name__)

ToolCaller = Callable[[str, str, dict[str, Any]], Awaitable[Any]]

MAX_REQUEST_BYTES = 1 << 20


@dataclasses.dataclass
class RunStats:
    calls: int = 0  # calls the bridge passed on to a server
    errors: int = 0  # of those, the ones that failed
    rejections: int = 0  # calls the bridge refused (allowlist, budget, deadline)
    bytes_returned: int = 0  # JSON bytes of the tool data (results) sent back to the program
    by_tool: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "errors": self.errors,
            "rejections": self.rejections,
            "bytes_returned": self.bytes_returned,
            "by_tool": dict(self.by_tool),
        }


@dataclasses.dataclass
class Run:
    id: str
    token_hash: str
    allow: frozenset[tuple[str, str]]
    budget: int
    deadline: float
    span_context: trace.SpanContext | None
    stats: RunStats = dataclasses.field(default_factory=RunStats)
    closed: bool = False


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status)


class _QuietServer(uvicorn.Server):
    """A uvicorn server that leaves signal handling to the main server."""

    @contextlib.contextmanager
    def capture_signals(self):  # type: ignore[override]
        yield


class Bridge:
    """Run tokens, the allowlist and the budget, in front of a tool caller."""

    def __init__(self, caller: ToolCaller, *, url: str = "", clock: Callable[[], float] = time.monotonic) -> None:
        self._caller = caller
        self.url = url
        self._clock = clock
        self._runs: dict[str, Run] = {}
        self._server: _QuietServer | None = None
        self._task: asyncio.Task[None] | None = None
        self.app = Starlette(routes=[
            Route("/call", self._call, methods=["POST"]),
            Route("/healthz", self._healthz, methods=["GET"]),
        ])

    # ---- runs

    def open_run(
        self,
        allow: frozenset[tuple[str, str]] | set[tuple[str, str]],
        *,
        budget: int = 200,
        ttl_s: float = 120.0,
        span_context: trace.SpanContext | None = None,
    ) -> tuple[Run, str]:
        """Registers a run and returns it with its one-time token."""
        token = secrets.token_urlsafe(32)
        if span_context is None:
            current = trace.get_current_span().get_span_context()
            span_context = current if current.is_valid else None
        run = Run(
            id=secrets.token_hex(6),
            token_hash=_hash(token),
            allow=frozenset(allow),
            budget=budget,
            deadline=self._clock() + ttl_s,
            span_context=span_context,
        )
        self._runs[run.token_hash] = run
        self._sweep()
        return run, token

    def close_run(self, run: Run) -> RunStats:
        """Revokes the run's token and returns what the run did."""
        run.closed = True
        self._runs.pop(run.token_hash, None)
        return run.stats

    def _sweep(self) -> None:
        now = self._clock()
        for key, run in list(self._runs.items()):
            if now > run.deadline + 300:
                self._runs.pop(key, None)

    @property
    def active_runs(self) -> int:
        return len(self._runs)

    # ---- HTTP

    async def _healthz(self, _: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def _call(self, request: Request) -> Response:
        auth = request.headers.get("authorization", "")
        scheme, _, token = auth.partition(" ")
        run = self._runs.get(_hash(token.strip())) if scheme.lower() == "bearer" and token.strip() else None
        if run is None or run.closed:
            return _error(401, "missing, unknown or revoked run token")
        if self._clock() > run.deadline:
            run.stats.rejections += 1
            return _error(401, "the run token expired with the run's deadline")

        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > MAX_REQUEST_BYTES:
            return _error(413, "request too large")
        raw = await request.body()
        if len(raw) > MAX_REQUEST_BYTES:
            return _error(413, "request too large")
        try:
            body = json.loads(raw)
            server, tool, args = body["server"], body["tool"], body.get("args") or {}
            if not isinstance(server, str) or not isinstance(tool, str) or not isinstance(args, dict):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            return _error(400, "expected JSON {server, tool, args}")

        if (server, tool) not in run.allow:
            run.stats.rejections += 1
            logger.info("run %s: refused %s.%s (not on the read allowlist)", run.id, server, tool)
            return _error(403, f"{server}.{tool} is not on the read allowlist")
        if run.stats.calls >= run.budget:
            run.stats.rejections += 1
            return _error(429, f"the run's budget of {run.budget} tool calls is used up")

        run.stats.calls += 1
        run.stats.by_tool[f"{server}.{tool}"] += 1
        parent = trace.set_span_in_context(trace.NonRecordingSpan(run.span_context)) if run.span_context else None
        with telemetry.tracer().start_as_current_span(
            f"bridge {server}.{tool}",
            context=parent,
            kind=trace.SpanKind.CLIENT,
            attributes={"mcp.server": server, "mcp.tool.name": tool, "sre_agent.run_id": run.id},
        ) as span:
            remaining = run.deadline - self._clock()
            try:
                result = await asyncio.wait_for(self._caller(server, tool, args), timeout=max(remaining, 0.1))
            except ToolCallError as e:
                run.stats.errors += 1
                span.set_attribute("error.type", "tool_error")
                return JSONResponse({"ok": False, "error": str(e)})
            except asyncio.TimeoutError:
                run.stats.errors += 1
                span.set_attribute("error.type", "deadline")
                return _error(504, "the run's deadline passed during the call")
            except Exception as e:  # pylint: disable=broad-exception-caught
                run.stats.errors += 1
                span.set_attribute("error.type", type(e).__name__)
                logger.info("run %s: %s.%s failed: %s", run.id, server, tool, type(e).__name__)
                return _error(502, f"{type(e).__name__}: {e}")
        # The same bytes as json.dumps({"ok": True, "result": result}); only the
        # result counts, so the benchmark compares it with what direct mode hands the model.
        data = json.dumps(result, default=str, separators=(",", ":"))
        run.stats.bytes_returned += len(data.encode("utf-8"))
        return Response('{"ok":true,"result":' + data + "}", media_type="application/json")

    # ---- server

    async def start(self, host: str = "0.0.0.0", port: int = 9000) -> None:
        if self._task is not None:
            return
        config = uvicorn.Config(self.app, host=host, port=port, log_level="warning", access_log=False,
                                lifespan="off")
        self._server = _QuietServer(config)
        self._task = asyncio.create_task(self._server.serve(), name="tool-bridge")
        for _ in range(200):
            if self._server.started or self._task.done():
                break
            await asyncio.sleep(0.02)
        if self._task.done():
            self._task.result()
        logger.info("tool bridge listening on %s:%d", host, port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._task, timeout=5)
        self._server = None
        self._task = None
