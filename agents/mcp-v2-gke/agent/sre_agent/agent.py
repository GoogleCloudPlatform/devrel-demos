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

"""The SRE agent in two modes, over the same servers, tools and identity.

direct: one McpToolset per server (read tools only, the agent's credentials
        through a header provider) plus the approval tool. The instruction
        asks for parallel calls when reads are independent.
code:   get_tool_stubs and run_program plus the approval tool, with a one-line
        index of the read tools in the instruction.

Both modes also get the wait tool (waiting.py), so either can pause while a
rollout finishes instead of checking again right away.

Both modes list tools through the same catalog (the server's ttlMs, or once
per session) and decode results the same way (adapters.py).
"""

from __future__ import annotations

import collections
import logging
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
from google.adk.tools.mcp_tool.mcp_tool import McpTool
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.adk.tools.tool_context import ToolContext

from . import adapters
from . import approvals
from . import waiting
from .codemode import sandbox as sandbox_mod
from .codemode import tools as codemode_tools
from .codemode.bridge import Bridge
from .config import Settings
from .servers import GoogleAuth
from .servers import ServerHub
from .servers import ServerSpec
from .servers import ToolCatalog

logger = logging.getLogger(__name__)


class Runtime:
    """What both modes share in one process: servers, bridge, sandboxes, approvals."""

    def __init__(
        self,
        settings: Settings,
        *,
        hub: ServerHub | None = None,
        sandboxes: sandbox_mod.SessionSandboxes | None = None,
        writer: approvals.FleetWriter | None = None,
        policy: approvals.ApprovalPolicy | None = None,
    ) -> None:
        self.settings = settings
        self.hub = hub or ServerHub(settings)
        self.bridge = Bridge(self.hub.call_read, url=settings.bridge_url)
        self.sandboxes = sandboxes or sandbox_mod.SessionSandboxes(settings)
        self.code_mode = codemode_tools.CodeMode(settings, self.hub, self.bridge, self.sandboxes)
        self.approvals = approvals.Approvals(writer or approvals.FleetWriter(settings), policy)

    async def start(self) -> None:
        """Starts the bridge; code mode needs it, direct mode doesn't."""
        await self.bridge.start(self.settings.bridge_host, self.settings.bridge_port)

    async def aclose(self) -> None:
        await self.bridge.stop()
        await self.sandboxes.close()
        await self.approvals.writer.aclose()
        await self.hub.aclose()


_runtime: Runtime | None = None


def runtime() -> Runtime:
    """The process-wide runtime, built from the environment on first use."""
    global _runtime
    if _runtime is None:
        _runtime = Runtime(Settings.from_env())
    return _runtime


def set_runtime(rt: Runtime | None) -> None:
    global _runtime
    _runtime = rt


# ---- direct mode


class CatalogToolset(McpToolset):
    """An McpToolset for one server whose tool list comes from the shared catalog.

    Calls go through ADK's McpTool as usual (ADK's MCP session, the header
    provider, the trace context in `_meta`); only the listing is shared, so
    both modes follow the same caching rule.
    """

    def __init__(self, spec: ServerSpec, catalog: ToolCatalog, google_auth: GoogleAuth | None) -> None:
        async def headers(_: ReadonlyContext) -> dict[str, str]:
            return await google_auth.headers() if (spec.google_auth and google_auth) else {}

        super().__init__(
            connection_params=StreamableHTTPConnectionParams(url=spec.url, timeout=30.0, sse_read_timeout=120.0),
            tool_filter=list(spec.read_tools),
            header_provider=headers,
        )
        self.spec = spec
        self._catalog = catalog
        self._built: collections.OrderedDict[str, list[BaseTool]] = collections.OrderedDict()

    async def get_tools(self, readonly_context: ReadonlyContext | None = None) -> list[BaseTool]:
        session_id = readonly_context.session.id if readonly_context is not None else ""
        try:
            listing = await self._catalog.listing(self.spec.name, session_id)
        except Exception as e:  # pylint: disable=broad-exception-caught
            logger.warning("tools of %s are unavailable: %s", self.spec.name, e)
            return []
        tools = self._built.get(listing.digest)
        if tools is None:
            tools = [
                McpTool(mcp_tool=t, mcp_session_manager=self._mcp_session_manager, header_provider=self._header_provider)
                for t in listing.tools
            ]
            self._built[listing.digest] = tools
            while len(self._built) > 4:
                self._built.popitem(last=False)
        return [t for t in tools if self._is_tool_selected(t, readonly_context)]


def decode_for_model(owners: dict[str, str]):
    """An after-tool callback that gives the model the decoded data of an MCP read tool."""

    def callback(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext,
                 tool_response: dict[str, Any]) -> dict[str, Any] | None:
        server = owners.get(tool.name)
        if server is None or not isinstance(tool, McpTool) or not isinstance(tool_response, dict):
            return None
        if "error" in tool_response and "content" not in tool_response:
            return None  # ADK's own error result for a failed call
        return adapters.for_model(server, tool.name, tool_response)

    return callback


# ---- instructions

def _environment(settings: Settings) -> str:
    p = settings.project or "PROJECT_ID"
    cluster = settings.cluster_parent or "projects/PROJECT_ID/locations/LOCATION/clusters/CLUSTER"
    return f"""\
You are an SRE agent for a small inference fleet on GKE:
- gemma-serve: vLLM serving Gemma 4 E2B on one L4 GPU (namespace inference, Deployment gemma-serve).
- chat-api: the API in front of gemma-serve (namespace apps, Deployment chat-api).
- loadgen: steady synthetic traffic to chat-api (namespace apps, Deployment loadgen).

Where things are:
- fleet tools (fleet-ops): health, rollouts and pods of the three services.
- GKE tools: use parent "{cluster}".
- Cloud Monitoring: name "projects/{p}"; query_range takes PromQL over Managed Service for Prometheus.
- Cloud Logging: resourceNames ["projects/{p}"], orderBy "timestamp desc", and a filter with a time range.
- Cloud Trace: projectId "{p}".
- toolbox tools: runbooks and past incidents.

How to work:
- Base every conclusion on tool data, and say which data supports it.
- Change things only with create_change_plan, then apply_change_plan, which asks a human to approve.
  Never say a change was applied unless apply_change_plan returned applied: true.
- To give something time (a rollout, a model restart), call wait(seconds) between checks instead of
  checking again right away.
- Finish with a short answer: what is wrong, the evidence, and the fix (or the plan waiting for approval)."""


def direct_instruction(settings: Settings) -> str:
    return _environment(settings) + """

Tools: call the read tools directly. When reads don't depend on each other, call them in parallel in
the same turn instead of one per turn."""


def code_instruction(settings: Settings, index: str) -> str:
    return _environment(settings) + f"""

Tools: you read data only by running Python.
1. Pick the tools you need from the index below.
2. Call get_tool_stubs once with all of them to get their typed signatures.
3. Write one program for run_program that makes all the reads (use parallel() for independent calls),
   filters and joins the results in Python, and prints one compact JSON object with just what you need.
   Only stdout comes back. If a program fails, fix it and run it again.
Writes are not possible from programs: create_change_plan and apply_change_plan are separate tool calls.

Read tools (server.tool(params, optional?)):
{index}"""


def build_agent(
    mode: str,
    rt: Runtime | None = None,
    *,
    approver: approvals.Approvals | None = None,
    model: Any = None,
) -> LlmAgent:
    """The agent for one mode. Building it calls no model and no server.

    approver and model replace the runtime's approval tool and the configured
    model for this agent only. The benchmark runner passes its own approvals,
    with a policy instead of a human, so adk web sessions in the same process
    keep asking the human.
    """
    rt = rt or runtime()
    settings = rt.settings
    write_tools = approvals.make_tools(approver or rt.approvals)
    shared_tools = [*write_tools, waiting.make_tool()]
    model = model or settings.model
    if mode == "direct":
        toolsets = [CatalogToolset(spec, rt.hub.catalog, rt.hub.google_auth) for spec in rt.hub.specs]
        return LlmAgent(
            name="sre_direct",
            model=model,
            description="SRE agent that calls MCP tools directly.",
            instruction=direct_instruction(settings),
            tools=[*toolsets, *shared_tools],
            after_tool_callback=decode_for_model(rt.hub.owners),
        )
    if mode == "code":

        async def instruction(ctx: ReadonlyContext) -> str:
            index = await rt.code_mode.index_text(ctx.session.id)
            return code_instruction(settings, index)

        return LlmAgent(
            name="sre_code",
            model=model,
            description="SRE agent that reads through Python programs over typed MCP tools.",
            instruction=instruction,
            tools=[*codemode_tools.make_tools(rt.code_mode), *shared_tools],
        )
    raise ValueError(f"unknown mode {mode!r}; use code or direct")
