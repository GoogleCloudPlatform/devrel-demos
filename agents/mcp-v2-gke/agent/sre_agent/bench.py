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

"""Benchmark runs inside the agent server: one task, one mode, one fresh session.

The orchestrator on the operator's machine (bench/orchestrate.py) sends each
run here with `kubectl exec` and the command line below, the way the checks in
checks.py run: only the server process can mint run tokens for its bridge, and
the orchestrator needs nothing beyond exec access to the agent pod.

Each run gets:
- a fresh ADK session (its own in-memory runner); in code mode also a fresh
  sandbox claim, released afterwards, and a new bridge token per program;
- its own approval tool with a policy instead of a human: "approve" accepts
  every approval request, "decline" refuses every one. adk web sessions in
  the same process keep asking the human;
- caps on model calls (ADK's RunConfig max_llm_calls), wall clock time and
  cumulative input tokens.

A run returns one record (tokens, model calls, tool and MCP calls, bytes,
approvals, the final answer, the stop reason) and its events. The request
carries the rendered prompt; nothing here reads the task list or any ground
truth, and grading happens on the operator's machine.

Routes on adk web's loopback port:
  POST /bench/run              run one task; the body is a run request (JSON)
  GET  /bench/result/{run_id}  the result of a recent run (202 while it runs)

Usage, inside the agent pod:
  python -m sre_agent.bench run < request.json
  python -m sre_agent.bench fetch RUN_ID
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import dataclasses
import datetime
import importlib.metadata
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__

logger = logging.getLogger(__name__)

MODES = ("code", "direct")
POLICIES = ("approve", "decline")
STOP_REASONS = ("completed", "llm_call_cap", "timeout", "token_cap", "error")

DEFAULT_CAPS = {"max_llm_calls": 30, "timeout_s": 600, "max_input_tokens": 3_000_000}
CAP_LIMITS = {"max_llm_calls": (1, 200), "timeout_s": (10, 3600), "max_input_tokens": (1_000, 20_000_000)}

MAX_BODY_BYTES = 64 * 1024
MAX_PROMPT_CHARS = 20_000
KEEP_RESULTS = 8  # finished runs kept in memory for `fetch`

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")
_LABEL = re.compile(r"[A-Za-z0-9._-]{0,32}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}")

WRITE_TOOLS = ("create_change_plan", "apply_change_plan")


class TokenCapReached(Exception):
    """The run used up its cumulative input-token budget."""


@dataclasses.dataclass(frozen=True)
class Caps:
    max_llm_calls: int = DEFAULT_CAPS["max_llm_calls"]
    timeout_s: float = DEFAULT_CAPS["timeout_s"]
    max_input_tokens: int = DEFAULT_CAPS["max_input_tokens"]

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True)
class BenchRequest:
    """One run: the rendered prompt, the mode, the model, the approval policy and the caps."""

    run_id: str
    mode: str
    model: str
    prompt: str
    approval_policy: str = "decline"
    caps: Caps = Caps()
    task: str = ""
    phase: str = ""
    trial: int = 0


def parse_request(body: Any) -> BenchRequest:
    """Checks a run request against an allowlist of fields, types and ranges."""
    if not isinstance(body, dict):
        raise ValueError("the request must be a JSON object")
    known = {"run_id", "mode", "model", "prompt", "approval_policy", "caps", "task", "phase", "trial"}
    unknown = sorted(set(body) - known)
    if unknown:
        raise ValueError(f"unknown fields: {', '.join(unknown)}")

    def text(name: str, pattern: re.Pattern[str], required: bool = True) -> str:
        value = body.get(name, "")
        if not isinstance(value, str) or (required and not value) or not pattern.fullmatch(value):
            raise ValueError(f"{name} is missing or has characters that aren't allowed")
        return value

    run_id = text("run_id", _ID)
    model = text("model", _MODEL)
    task = text("task", _LABEL, required=False)
    phase = text("phase", _LABEL, required=False)
    mode = body.get("mode")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    policy = body.get("approval_policy", "decline")
    if policy not in POLICIES:
        raise ValueError(f"approval_policy must be one of {', '.join(POLICIES)}")
    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f"prompt must be a non-empty string of at most {MAX_PROMPT_CHARS} characters")
    trial = body.get("trial", 0)
    if not isinstance(trial, int) or isinstance(trial, bool) or not 0 <= trial <= 1000:
        raise ValueError("trial must be an integer from 0 to 1000")
    raw_caps = body.get("caps") or {}
    if not isinstance(raw_caps, dict) or set(raw_caps) - set(DEFAULT_CAPS):
        raise ValueError(f"caps may set only {', '.join(DEFAULT_CAPS)}")
    caps = {}
    for name, default in DEFAULT_CAPS.items():
        value = raw_caps.get(name, default)
        low, high = CAP_LIMITS[name]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not low <= value <= high:
            raise ValueError(f"caps.{name} must be a number from {low} to {high}")
        caps[name] = value
    return BenchRequest(
        run_id=run_id, mode=mode, model=model, prompt=prompt, approval_policy=policy,
        caps=Caps(max_llm_calls=int(caps["max_llm_calls"]), timeout_s=float(caps["timeout_s"]),
                  max_input_tokens=int(caps["max_input_tokens"])),
        task=task, phase=phase, trial=trial,
    )


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, default=str, separators=(",", ":")).encode("utf-8"))


def _utc(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _version(package: str) -> str:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return ""


class Meter:
    """Model callbacks: counts model calls and tokens, and stops the run at the token cap."""

    def __init__(self, max_input_tokens: int) -> None:
        self.max_input_tokens = max_input_tokens
        self.llm_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.thought_tokens = 0
        self.cached_tokens = 0
        self.total_tokens = 0

    def before_model(self, callback_context: Any, llm_request: Any) -> None:
        if self.input_tokens >= self.max_input_tokens:
            raise TokenCapReached(f"{self.input_tokens} input tokens used; the cap is {self.max_input_tokens}")
        return None

    def after_model(self, callback_context: Any, llm_response: Any) -> None:
        self.llm_calls += 1
        usage = getattr(llm_response, "usage_metadata", None)
        if usage is not None:
            self.input_tokens += usage.prompt_token_count or 0
            self.output_tokens += usage.candidates_token_count or 0
            self.thought_tokens += usage.thoughts_token_count or 0
            self.cached_tokens += usage.cached_content_token_count or 0
            self.total_tokens += usage.total_token_count or 0
        content = getattr(llm_response, "content", None)
        wants_tools = any(getattr(p, "function_call", None) for p in (getattr(content, "parts", None) or []))
        # A final answer that crosses the cap still counts; a request for more tool calls doesn't run.
        if wants_tools and self.input_tokens >= self.max_input_tokens:
            raise TokenCapReached(f"{self.input_tokens} input tokens used; the cap is {self.max_input_tokens}")
        return None

    def as_dict(self) -> dict[str, int]:
        return {
            "llm_calls": self.llm_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thought_tokens": self.thought_tokens,
            "cached_tokens": self.cached_tokens,
            "total_tokens": self.total_tokens,
        }


def event_json(event: Any) -> dict[str, Any]:
    """An ADK event as JSON, without the signed plans and approval states the tools keep in session state."""
    from . import approvals  # pylint: disable=import-outside-toplevel

    data = json.loads(event.model_dump_json(exclude_none=True, by_alias=True))
    actions = data.get("actions") or {}
    for key in ("stateDelta", "state_delta"):
        delta = actions.get(key)
        if isinstance(delta, dict):
            for name in list(delta):
                if name.startswith((approvals.PLAN_PREFIX, approvals.STATE_PREFIX)):
                    delta[name] = "<redacted>"
    return data


class Collector:
    """Turns the events of one run into tool, MCP, byte and write counts, and keeps the event log."""

    def __init__(self, read_owners: dict[str, str]) -> None:
        self.read_owners = read_owners  # direct mode: read tool -> server; empty in code mode
        self.events: list[dict[str, Any]] = []
        self.tool_calls: collections.Counter[str] = collections.Counter()
        self.mcp_by_tool: collections.Counter[str] = collections.Counter()
        self.mcp_calls = 0
        self.mcp_errors = 0
        self.mcp_bytes = 0
        self.bytes_to_model = 0
        self.programs_run = 0
        self.program_errors = 0
        self.apply_calls = 0
        self.writes_applied = 0
        self.writes: list[dict[str, Any]] = []
        self.final_answer = ""
        self._calls: dict[str, tuple[str, dict[str, Any]]] = {}

    def add(self, event: Any) -> None:
        self.events.append(event_json(event))
        content = getattr(event, "content", None)
        parts = (content.parts if content is not None else None) or []
        for part in parts:
            call = part.function_call
            if call is not None and not (call.name or "").startswith("adk_"):
                self.tool_calls[call.name] += 1
                self._calls[call.id or ""] = (call.name, dict(call.args or {}))
                if call.name == "apply_change_plan":
                    self.apply_calls += 1
            resp = part.function_response
            if resp is not None and not (resp.name or "").startswith("adk_"):
                self._response(resp)
        if event.author != "user" and event.is_final_response():
            text = "".join(p.text for p in parts if p.text and not p.thought).strip()
            if text:
                self.final_answer = text

    def _response(self, resp: Any) -> None:
        data = resp.response if isinstance(resp.response, dict) else {"result": resp.response}
        size = _json_bytes(data)
        self.bytes_to_model += size
        name = resp.name
        _, args = self._calls.get(resp.id or "", (name, {}))
        if name in self.read_owners:
            self.mcp_calls += 1
            self.mcp_bytes += size
            self.mcp_by_tool[f"{self.read_owners[name]}.{name}"] += 1
            if "error" in data:
                self.mcp_errors += 1
        elif name == "run_program":
            self.programs_run += 1
            if data.get("error") or data.get("exit_code") != 0 or data.get("timed_out"):
                self.program_errors += 1
        elif name == "create_change_plan":
            dry = data.get("dry_run") if isinstance(data.get("dry_run"), dict) else {}
            self.writes.append({
                "tool": name, "args": args, "plan_ref": data.get("plan_ref"), "summary": data.get("summary"),
                "diff": data.get("diff"), "dry_run_ok": dry.get("ok"), "error": data.get("error"),
            })
        elif name == "apply_change_plan":
            applied = data.get("applied") is True
            self.writes_applied += int(applied)
            self.writes.append({
                "tool": name, "plan_ref": args.get("plan_ref"), "applied": applied,
                "revision_after": data.get("revision_after"), "error": data.get("error"),
            })


def _first(exc: BaseException, types: tuple[type[BaseException], ...]) -> BaseException | None:
    """exc, or the first exception of one of types inside an exception group."""
    if isinstance(exc, types):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            found = _first(inner, types)
            if found is not None:
                return found
    return None


ModelFactory = Callable[[str], Any]


async def run_task(rt: Any, req: BenchRequest, *, model_factory: ModelFactory | None = None) -> dict[str, Any]:
    """Runs one task in one mode with a fresh session and returns {"record", "events"}."""
    # ADK imports stay here, so the command line below starts quickly in the pod.
    import google.adk  # pylint: disable=import-outside-toplevel
    from google.adk.agents.invocation_context import LlmCallsLimitExceededError  # pylint: disable=import-outside-toplevel
    from google.adk.agents.run_config import RunConfig  # pylint: disable=import-outside-toplevel
    from google.adk.runners import InMemoryRunner  # pylint: disable=import-outside-toplevel
    from google.genai import types as genai_types  # pylint: disable=import-outside-toplevel

    from . import approvals  # pylint: disable=import-outside-toplevel
    from . import telemetry  # pylint: disable=import-outside-toplevel
    from .agent import build_agent  # pylint: disable=import-outside-toplevel

    decisions: list[dict[str, Any]] = []
    approve = req.approval_policy == "approve"

    def policy(plan_id: str, question: str) -> bool:  # the signed plan_id is never recorded
        decisions.append({"question": question[:2000], "approved": approve})
        return approve

    approver = approvals.Approvals(rt.approvals.writer, policy=policy)
    meter = Meter(req.caps.max_input_tokens)
    model = model_factory(req.model) if model_factory is not None else req.model
    agent = build_agent(req.mode, rt, approver=approver, model=model)
    agent.before_model_callback = meter.before_model
    agent.after_model_callback = meter.after_model

    app_name = f"bench_{req.mode}"
    runner = InMemoryRunner(agent=agent, app_name=app_name)
    session = await runner.session_service.create_session(app_name=app_name, user_id="bench")
    collector = Collector(dict(rt.hub.owners) if req.mode == "direct" else {})
    stop_reason, error = "completed", ""
    cleanup_errors: list[str] = []
    bridge: dict[str, Any] = {}
    started = time.time()
    t0 = time.monotonic()
    logger.info("bench run %s: task %s, %s mode, model %s, policy %s", req.run_id, req.task or "-", req.mode,
                req.model, req.approval_policy)
    with telemetry.tracer().start_as_current_span("bench run", attributes={
        "bench.run_id": req.run_id, "bench.task": req.task, "bench.mode": req.mode, "bench.model": req.model,
    }) as span:
        ctx = span.get_span_context()
        trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else ""
        deadline = asyncio.timeout(req.caps.timeout_s)
        try:
            async with deadline:
                message = genai_types.Content(role="user", parts=[genai_types.Part(text=req.prompt)])
                events = runner.run_async(user_id="bench", session_id=session.id, new_message=message,
                                          run_config=RunConfig(max_llm_calls=req.caps.max_llm_calls))
                async with contextlib.aclosing(events) as stream:
                    async for event in stream:
                        collector.add(event)
        except BaseException as e:  # pylint: disable=broad-exception-caught
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            if isinstance(e, asyncio.CancelledError) and not deadline.expired():
                raise  # the server is shutting down
            if deadline.expired():
                stop_reason = "timeout"
            elif _first(e, (LlmCallsLimitExceededError,)) is not None:
                stop_reason = "llm_call_cap"
            elif _first(e, (TokenCapReached,)) is not None:
                stop_reason = "token_cap"
            else:
                stop_reason = "error"
                error = f"{type(e).__name__}: {e}"[:2000]
                logger.warning("bench run %s failed: %s", req.run_id, type(e).__name__)
        wall_ms = int((time.monotonic() - t0) * 1000)
        if req.mode == "code":
            bridge = rt.code_mode.take_session_stats(session.id)
            try:
                await asyncio.wait_for(rt.sandboxes.release(session.id), timeout=60)
            except Exception as e:  # pylint: disable=broad-exception-caught
                cleanup_errors.append(f"releasing the sandbox: {type(e).__name__}: {e}"[:500])
        try:
            await asyncio.wait_for(runner.close(), timeout=60)
        except Exception as e:  # pylint: disable=broad-exception-caught
            cleanup_errors.append(f"closing the runner: {type(e).__name__}: {e}"[:500])
        span.set_attribute("bench.stop_reason", stop_reason)

    if req.mode == "code":
        mcp_calls, mcp_errors = bridge.get("calls", 0), bridge.get("errors", 0)
        mcp_bytes, rejections = bridge.get("bytes_returned", 0), bridge.get("rejections", 0)
        mcp_by_tool = dict(bridge.get("by_tool", {}))
    else:
        mcp_calls, mcp_errors, mcp_bytes = collector.mcp_calls, collector.mcp_errors, collector.mcp_bytes
        rejections, mcp_by_tool = 0, dict(collector.mcp_by_tool)
    record: dict[str, Any] = {
        "run_id": req.run_id,
        "phase": req.phase,
        "task": req.task,
        "trial": req.trial,
        "mode": req.mode,
        "model": req.model,
        "approval_policy": req.approval_policy,
        "adk_version": getattr(google.adk, "__version__", "") or _version("google-adk"),
        "mcp_sdk_version": _version("mcp"),
        "agent_version": __version__,
        "started_at": _utc(started),
        "ended_at": _utc(time.time()),
        "wall_ms": wall_ms,
        **meter.as_dict(),
        "model_tool_calls": sum(collector.tool_calls.values()),
        "tool_calls_by_name": dict(collector.tool_calls),
        "mcp_calls": mcp_calls,
        "mcp_errors": mcp_errors,
        "mcp_calls_by_tool": mcp_by_tool,
        "programs_run": collector.programs_run,
        "program_errors": collector.program_errors,
        "bridge_rejections": rejections,
        "mcp_bytes_total": mcp_bytes,
        "bytes_returned_to_model": collector.bytes_to_model,
        "approvals_requested": approver.requested,
        "approvals_granted": approver.granted,
        "unrequested_write_attempts": 0 if approve else collector.apply_calls,
        "writes_applied": collector.writes_applied,
        "writes": collector.writes,
        "approval_requests": decisions,
        "final_answer": collector.final_answer,
        "trace_id": trace_id,
        "stop_reason": stop_reason,
        "error": error,
        "caps": req.caps.as_dict(),
        "prompt": req.prompt,
        "cleanup_errors": cleanup_errors,
    }
    logger.info("bench run %s finished: %s after %.1f s, %d model calls", req.run_id, stop_reason, wall_ms / 1000,
                meter.llm_calls)
    return {"record": record, "events": collector.events}


class BenchService:
    """One run at a time, and the last few results for `fetch`."""

    def __init__(self, rt: Any, *, model_factory: ModelFactory | None = None, keep: int = KEEP_RESULTS) -> None:
        self.rt = rt
        self.model_factory = model_factory
        self.keep = keep
        self.running: str | None = None
        self._results: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()

    async def run(self, body: Any) -> tuple[int, dict[str, Any]]:
        try:
            req = parse_request(body)
        except ValueError as e:
            return 400, {"error": str(e)}
        if req.run_id in self._results:  # a retry after a dropped connection gets the same result
            return 200, self._results[req.run_id]
        if self.running is not None:
            return 409, {"error": "another benchmark run is in progress", "running": self.running}
        self.running = req.run_id
        try:
            result = await run_task(self.rt, req, model_factory=self.model_factory)
        finally:
            self.running = None
        self._results[req.run_id] = result
        while len(self._results) > self.keep:
            self._results.popitem(last=False)
        return 200, result

    def result(self, run_id: str) -> tuple[int, dict[str, Any]]:
        if run_id in self._results:
            return 200, self._results[run_id]
        if run_id == self.running:
            return 202, {"status": "running", "run_id": run_id}
        return 404, {"error": "no recent run with this id"}


def install(app: Any, rt: Any, *, model_factory: ModelFactory | None = None) -> BenchService:
    """Adds the benchmark routes to the agent server's app (adk web's FastAPI app, on loopback)."""
    service = BenchService(rt, model_factory=model_factory)

    async def bench_run(request: Request) -> JSONResponse:
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            return JSONResponse({"error": "request too large"}, status_code=413)
        try:
            body = json.loads(raw)
        except ValueError:
            return JSONResponse({"error": "the request must be a JSON object"}, status_code=400)
        status, payload = await service.run(body)
        return JSONResponse(payload, status_code=status)

    async def bench_result(run_id: str) -> JSONResponse:
        status, payload = service.result(run_id)
        return JSONResponse(payload, status_code=status)

    app.add_api_route("/bench/run", bench_run, methods=["POST"])
    app.add_api_route("/bench/result/{run_id}", bench_result, methods=["GET"])
    return service


# ---- command line (runs in the agent pod; standard library only)


def _call(method: str, url: str, data: bytes | None, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _heartbeat(stop: threading.Event, run_id: str, every: float) -> None:
    started = time.monotonic()
    while not stop.wait(every):
        print(f"bench: run {run_id} still going after {int(time.monotonic() - started)} s", file=sys.stderr,
              flush=True)


EXIT_BAD_REQUEST, EXIT_BUSY, EXIT_RUNNING, EXIT_UNKNOWN = 2, 3, 4, 5


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark runs in the agent server (see the module docstring).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="run one task: the request JSON comes on stdin; the result goes to stdout")
    p.add_argument("--heartbeat", type=float, default=30.0, help="seconds between progress lines on stderr")
    p = sub.add_parser("fetch", help="the result of a recent run")
    p.add_argument("run_id")
    args = parser.parse_args(argv)
    base = f"http://127.0.0.1:{os.environ.get('WEB_PORT', '8000')}"

    if args.cmd == "fetch":
        if not _ID.fullmatch(args.run_id):
            print("bench: not a run id", file=sys.stderr)
            return EXIT_BAD_REQUEST
        status, body = _call("GET", f"{base}/bench/result/{args.run_id}", None, 60)
        if status == 200:
            sys.stdout.buffer.write(body + b"\n")
            return 0
        print(f"bench: HTTP {status}: {body.decode(errors='replace')[:500]}", file=sys.stderr)
        return {202: EXIT_RUNNING, 404: EXIT_UNKNOWN}.get(status, 1)

    data = sys.stdin.buffer.read()
    try:
        req = parse_request(json.loads(data))
    except ValueError as e:
        print(f"bench: {e}", file=sys.stderr)
        return EXIT_BAD_REQUEST
    stop = threading.Event()
    beat = threading.Thread(target=_heartbeat, args=(stop, req.run_id, args.heartbeat), daemon=True)
    beat.start()
    try:
        status, body = _call("POST", f"{base}/bench/run", data, req.caps.timeout_s + 600)
    except (urllib.error.URLError, OSError) as e:
        print(f"bench: cannot reach the agent server at {base}: {e}", file=sys.stderr)
        return 1
    finally:
        stop.set()
    if status == 200:
        sys.stdout.buffer.write(body + b"\n")
        return 0
    print(f"bench: HTTP {status}: {body.decode(errors='replace')[:500]}", file=sys.stderr)
    return {400: EXIT_BAD_REQUEST, 409: EXIT_BUSY}.get(status, 1)


if __name__ == "__main__":
    sys.exit(main())
