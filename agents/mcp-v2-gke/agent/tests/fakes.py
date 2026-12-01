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

"""Test doubles: MCP servers on local ports, a local-process sandbox, a scripted model."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from typing import Literal
from typing import TypedDict

import uvicorn
from mcp.server.caching import CacheHint
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ThreadedServer:
    """Runs an ASGI app with uvicorn in a thread, on a free local port."""

    def __init__(self, app: Any, port: int | None = None) -> None:
        self.port = port or free_port()
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning", lifespan="on")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        asyncio.run(self.server.serve())

    def __enter__(self) -> ThreadedServer:
        self.thread.start()
        deadline = time.time() + 15
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("test server did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class Health(TypedDict):
    service: str
    p95_ms: float
    ready_replicas: int


class Pod(TypedDict):
    name: str
    restarts: int
    last_termination_reason: str | None


class Pods(TypedDict):
    pods: list[Pod]


class NodePoolResult(TypedDict, total=False):
    nodePool: str
    errors: list[dict[str, Any]]


def make_fleet_server(*, ttl_ms: int | None = 300000) -> MCPServer:
    """A small fleet-ops look-alike: typed read tools, plus a write tool the bridge must refuse."""
    hints = {"tools/list": CacheHint(ttl_ms=ttl_ms, scope="public")} if ttl_ms else None
    srv = MCPServer("fake-fleet", cache_hints=hints)

    @srv.tool(annotations=READ_ONLY)
    def get_service_health(service: Literal["chat-api", "gemma-serve", "loadgen"]) -> Health:
        """Latency and readiness of one service."""
        return {"service": service, "p95_ms": 9900.0 if service == "gemma-serve" else 120.0, "ready_replicas": 1}

    @srv.tool(annotations=READ_ONLY)
    def get_pod_status(service: str) -> Pods:
        """Pods of one service."""
        if service == "missing":
            raise ToolError("no such service: missing")
        return {"pods": [
            {"name": f"{service}-a", "restarts": 4, "last_termination_reason": "OOMKilled"},
            {"name": f"{service}-b", "restarts": 0, "last_termination_reason": None},
        ]}

    @srv.tool()
    def apply_change_plan(plan_id: str) -> dict[str, Any]:
        """A write tool. The bridge must never pass a call to it."""
        raise AssertionError("apply_change_plan reached the fake server")

    return srv


def make_gke_server() -> MCPServer:
    """A GKE look-alike with a JSON document inside a string field."""
    srv = MCPServer("fake-gke")

    @srv.tool(annotations=READ_ONLY)
    def get_node_pool(name: str) -> NodePoolResult:
        """A node pool, as JSON inside a string."""
        return {"nodePool": json.dumps({"name": name.rsplit("/", 1)[-1], "autoscaling": {"maxNodeCount": 1}})}

    return srv


def mcp_app(srv: MCPServer) -> Any:
    return srv.streamable_http_app(stateless_http=True, json_response=True)


# ---- a sandbox that runs programs as local processes


class _Files:
    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.writes: list[str] = []

    async def write(self, path: str, content: str | bytes, timeout: int = 60) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode() if isinstance(content, str) else content)
        self.writes.append(path)


class _Result:
    def __init__(self, stdout: str, stderr: str, exit_code: int) -> None:
        self.stdout, self.stderr, self.exit_code, self.timed_out = stdout, stderr, exit_code, False


class _Commands:
    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.commands: list[str] = []

    async def run(self, command: str, timeout: int = 60, command_timeout: float | None = None) -> _Result:
        self.commands.append(command)
        # The stock runtime runs `/bin/sh -c COMMAND` in its base directory.
        # Here python3 must be this interpreter, so the command runs with it first on PATH.
        env = {"PATH": f"{pathlib.Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(self.root)}
        proc = await asyncio.create_subprocess_exec(
            "/bin/sh", "-c", command, cwd=self.root, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), timeout=command_timeout or timeout)
        return _Result(out.decode(), err.decode(), proc.returncode)


class LocalSandbox:
    def __init__(self, root: pathlib.Path, claim_name: str) -> None:
        self.root = root
        self.claim_name = claim_name
        self.files = _Files(root)
        self.commands = _Commands(root)
        self.is_active = True


class LocalSandboxClient:
    """Stands in for AsyncSandboxClient: each claim is a temporary directory."""

    def __init__(self, base: pathlib.Path) -> None:
        self.base = base
        self.created: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        self.sandboxes: dict[str, LocalSandbox] = {}

    async def create_sandbox(self, warmpool: str, namespace: str = "default", sandbox_ready_timeout: int = 180,
                             labels: dict[str, str] | None = None, **kwargs: Any) -> LocalSandbox:
        name = f"claim-{len(self.created) + 1}"
        root = self.base / name
        root.mkdir(parents=True)
        self.created.append({"warmpool": warmpool, "namespace": namespace, "labels": labels, **kwargs})
        sb = LocalSandbox(root, name)
        self.sandboxes[name] = sb
        return sb

    async def delete_sandbox(self, claim_name: str, namespace: str = "default") -> None:
        self.deleted.append(claim_name)
        self.sandboxes.pop(claim_name, None)

    async def close(self) -> None:
        pass


# ---- a scripted model


def _function_responses(llm_request: Any) -> list[Any]:
    return [p.function_response for c in llm_request.contents for p in (c.parts or []) if p.function_response]


def approval_script_llm():
    """A model that plans a no-op scale of chat-api, applies it, then reports the result."""
    from google.adk.models.base_llm import BaseLlm  # pylint: disable=import-outside-toplevel
    from google.adk.models.llm_response import LlmResponse  # pylint: disable=import-outside-toplevel
    from google.genai import types as genai_types  # pylint: disable=import-outside-toplevel

    class ApprovalScriptLlm(BaseLlm):
        model: str = "scripted-approval"

        async def generate_content_async(self, llm_request, stream=False):
            responses = _function_responses(llm_request)
            last = responses[-1] if responses else None
            if last is None:
                part = genai_types.Part(function_call=genai_types.FunctionCall(
                    name="create_change_plan", args={"service": "chat-api", "action": "scale", "replicas": 2}))
            elif last.name == "create_change_plan":
                part = genai_types.Part(function_call=genai_types.FunctionCall(
                    name="apply_change_plan", args={"plan_ref": last.response["plan_ref"]}))
            else:
                part = genai_types.Part(text="result: " + json.dumps(last.response, sort_keys=True))
            yield LlmResponse(content=genai_types.Content(role="model", parts=[part]))

    return ApprovalScriptLlm()


@contextlib.contextmanager
def env(**values: str):
    old = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
