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

"""The MCP servers the agent reads from, and its MCP clients for them.

Both modes use the same servers, the same read tools and the same identity:
every call leaves the agent pod with the agent's credentials.

- ServerSpec lists each server's URL, how it authenticates and its read
  tools (the allowlist both modes and the bridge enforce).
- McpConnection keeps one MCP client per server open in a background task.
  The client negotiates the protocol revision with each server, so nothing
  here pins a version.
- ToolCatalog caches each server's tool list for as long as the server's
  `ttlMs` allows, and once per session for a server that sends no TTL. The
  code-mode index and stubs and the direct-mode toolsets all read from it.
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import datetime
import hashlib
import json
import logging
import time
from collections.abc import Awaitable
from collections.abc import Callable
from typing import Any

import anyio
import httpx2
from mcp import Client
from mcp import types
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from . import __version__
from .config import Settings

logger = logging.getLogger(__name__)

CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
CLIENT_INFO = types.Implementation(name="mcp-v2-gke-sre-agent", version=__version__)

GKE_READ_TOOLS = (
    "list_clusters",
    "get_cluster",
    "list_node_pools",
    "get_node_pool",
    "list_operations",
    "get_operation",
    "get_k8s_cluster_info",
    "get_k8s_version",
    "list_k8s_api_resources",
    "get_k8s_resource",
    "describe_k8s_resource",
    "list_k8s_events",
    "get_k8s_logs",
    "get_k8s_rollout_status",
    "check_k8s_auth",
)
# Tools that diagnose on the server side and return a JSON summary. Off by
# default (GKE_DIAGNOSIS_TOOLS=1 adds them), so both modes start from the same
# typed building blocks.
GKE_DIAGNOSIS_TOOLS = (
    "diagnose_k8s_workload",
    "get_k8s_cluster_health",
    "get_k8s_log_summary",
    "list_k8s_cluster_issues",
)
MONITORING_READ_TOOLS = (
    "query_range",
    "list_timeseries",
    "list_metric_descriptors",
    "list_alert_policies",
    "list_alerts",
)
LOGGING_READ_TOOLS = ("list_log_entries", "list_log_names")
TRACE_READ_TOOLS = ("list_traces", "get_trace")
FLEET_READ_TOOLS = ("get_service_health", "list_rollouts", "get_pod_status")
TOOLBOX_READ_TOOLS = ("search_runbooks", "get_runbook", "recent_incidents")


@dataclasses.dataclass(frozen=True)
class ServerSpec:
    """One MCP server: where it is, how to authenticate, which tools to read."""

    name: str  # the module name in code mode and the bridge's server key
    title: str
    url: str
    read_tools: tuple[str, ...]
    google_auth: bool = False  # ADC bearer token and x-goog-user-project
    rows: bool = False  # tools return rows as JSON text (MCP Toolbox)


def server_specs(settings: Settings) -> list[ServerSpec]:
    """The servers both modes read from, in the order the index lists them."""
    gke_tools = GKE_READ_TOOLS + (GKE_DIAGNOSIS_TOOLS if settings.gke_diagnosis_tools else ())
    specs = [
        ServerSpec("fleet", "fleet-ops (the inference fleet)", settings.fleet_ops_url, FLEET_READ_TOOLS),
        ServerSpec("gke", "GKE", settings.gke_mcp_url, gke_tools, google_auth=True),
        ServerSpec("monitoring", "Cloud Monitoring", settings.monitoring_mcp_url, MONITORING_READ_TOOLS,
                   google_auth=True),
        ServerSpec("logging", "Cloud Logging", settings.logging_mcp_url, LOGGING_READ_TOOLS, google_auth=True),
        ServerSpec("trace", "Cloud Trace", settings.trace_mcp_url, TRACE_READ_TOOLS, google_auth=True),
        ServerSpec("toolbox", "MCP Toolbox (runbooks and incidents)", settings.toolbox_url, TOOLBOX_READ_TOOLS,
                   rows=True),
    ]
    if settings.servers:
        unknown = set(settings.servers) - {s.name for s in specs}
        if unknown:
            raise ValueError(f"MCP_SERVERS names unknown servers: {', '.join(sorted(unknown))}")
        specs = [s for s in specs if s.name in settings.servers]
    return [s for s in specs if s.url]


def tool_owners(specs: list[ServerSpec]) -> dict[str, str]:
    """Tool name -> server name. Direct mode exposes bare tool names, so they must be unique."""
    owners: dict[str, str] = {}
    for spec in specs:
        for tool in spec.read_tools:
            if tool in owners:
                raise ValueError(f"tool {tool!r} is on both {owners[tool]} and {spec.name}")
            owners[tool] = spec.name
    return owners


# ---- Authentication

HeaderProvider = Callable[[], Awaitable[dict[str, str]]]


class GoogleAuth:
    """Bearer tokens from Application Default Credentials (Workload Identity in the pod)."""

    def __init__(self, project: str, *, refresh_margin_s: float = 300.0) -> None:
        self._project = project
        self._margin = refresh_margin_s
        self._credentials: Any = None
        self._lock = asyncio.Lock()

    def _expired(self) -> bool:
        creds = self._credentials
        if creds is None or not creds.token or not creds.valid:
            return True
        expiry = getattr(creds, "expiry", None)  # naive UTC, as google-auth keeps it
        if expiry is None:
            return False
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        return (expiry - now).total_seconds() < self._margin

    def _refresh(self) -> None:
        import google.auth
        import google.auth.transport.requests

        if self._credentials is None:
            self._credentials, _ = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
        self._credentials.refresh(google.auth.transport.requests.Request())

    async def headers(self) -> dict[str, str]:
        async with self._lock:
            if self._expired():
                await asyncio.to_thread(self._refresh)
            token = self._credentials.token
        out = {"Authorization": f"Bearer {token}"}
        if self._project:
            out["x-goog-user-project"] = self._project
        return out


class TokenFileAuth:
    """A bearer token read from a file on every request (a projected token rotates)."""

    def __init__(self, path: str) -> None:
        self._path = path

    async def headers(self) -> dict[str, str]:
        token = (await asyncio.to_thread(_read_text, self._path)).strip()
        if not token:
            raise RuntimeError(f"the token file {self._path} is empty")
        return {"Authorization": f"Bearer {token}"}


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


class _HeaderAuth(httpx2.Auth):
    """Adds the provider's headers to every request of an httpx2 client."""

    def __init__(self, provider: HeaderProvider) -> None:
        self._provider = provider

    async def async_auth_flow(self, request: httpx2.Request):  # type: ignore[override]
        for name, value in (await self._provider()).items():
            request.headers[name] = value
        yield request


# ---- Connections

# Errors after which the connection is rebuilt and a read is tried once more.
_RECONNECT_ERRORS: tuple[type[BaseException], ...] = (
    httpx2.TransportError,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    anyio.EndOfStream,
    ConnectionError,
)


def _is_reconnectable(exc: BaseException) -> bool:
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_reconnectable(e) for e in exc.exceptions)
    if isinstance(exc, _RECONNECT_ERRORS):
        return True
    # A server that forgot our session answers 404; the SDK reports it as an MCPError.
    return isinstance(exc, MCPError) and "session" in exc.message.lower() and "terminated" in exc.message.lower()


class McpConnection:
    """One long-lived MCP client for one server.

    The client lives in a background task that enters and exits its context
    (the task that opens the client's task groups also closes them); other
    tasks share it, since an MCP session multiplexes concurrent requests.
    """

    def __init__(
        self,
        name: str,
        url: str,
        auth: HeaderProvider | None = None,
        *,
        timeout_s: float = 60.0,
        connect_timeout_s: float = 10.0,
    ) -> None:
        self.name = name
        self.url = url
        self._auth = auth
        self._timeout = timeout_s
        self._connect_timeout = connect_timeout_s
        self._client: Client | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop: asyncio.Event | None = None
        self._lock = asyncio.Lock()

    @property
    def protocol_version(self) -> str | None:
        return self._client.protocol_version if self._client is not None else None

    async def _own(self, ready: asyncio.Event, stop: asyncio.Event, box: dict[str, Any]) -> None:
        try:
            auth = _HeaderAuth(self._auth) if self._auth else None
            timeout = httpx2.Timeout(self._timeout, connect=self._connect_timeout)
            async with httpx2.AsyncClient(auth=auth, timeout=timeout) as http:
                async with Client(
                    streamable_http_client(self.url, http_client=http),
                    mode="auto",
                    cache=None,
                    client_info=CLIENT_INFO,
                    read_timeout_seconds=self._timeout,
                ) as client:
                    # The negotiated revision is a detail, so it is logged at debug level only.
                    logger.debug("connected to %s, protocol %s", self.name, client.protocol_version)
                    box["client"] = client
                    ready.set()
                    await stop.wait()
        except asyncio.CancelledError:
            if not ready.is_set():
                box["error"] = ConnectionError(f"connecting to {self.name} was cancelled")
                ready.set()
            raise
        except BaseException as e:  # pylint: disable=broad-exception-caught
            if not ready.is_set():
                box["error"] = e
                ready.set()
            else:
                logger.info("connection to %s ended: %s", self.name, type(e).__name__)

    async def client(self) -> Client:
        async with self._lock:
            if self._client is not None and self._task is not None and not self._task.done():
                return self._client
            ready = asyncio.Event()
            stop = asyncio.Event()
            box: dict[str, Any] = {}
            task = asyncio.create_task(self._own(ready, stop, box), name=f"mcp-{self.name}")
            await ready.wait()
            if "error" in box:
                await asyncio.gather(task, return_exceptions=True)
                raise box["error"]
            self._client, self._task, self._stop = box["client"], task, stop
            return self._client

    async def reset(self) -> None:
        async with self._lock:
            task, stop = self._task, self._stop
            self._client = self._task = self._stop = None
        if stop is not None:
            stop.set()
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5)
            except (asyncio.TimeoutError, Exception):  # pylint: disable=broad-exception-caught
                task.cancel()

    aclose = reset

    async def list_tools(self) -> types.ListToolsResult:
        """All pages of tools/list, with the first page's ttlMs and cacheScope."""

        async def go() -> types.ListToolsResult:
            client = await self.client()
            first = await client.list_tools()
            tools = list(first.tools)
            cursor = first.next_cursor
            pages = 1
            while cursor and pages < 50:
                page = await client.list_tools(cursor=cursor)
                tools.extend(page.tools)
                cursor = page.next_cursor
                pages += 1
            return first.model_copy(update={"tools": tools, "next_cursor": None})

        return await self._with_reconnect(go)

    async def call_tool(self, name: str, arguments: dict[str, Any], *, meta: dict[str, Any] | None = None
                        ) -> types.CallToolResult:
        """A read: retried once on a fresh connection if the transport fails."""

        async def go() -> types.CallToolResult:
            client = await self.client()
            return await client.call_tool(name, arguments, meta=meta)

        return await self._with_reconnect(go)

    async def call_tool_once(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        meta: dict[str, Any] | None = None,
        input_responses: dict[str, Any] | None = None,
        request_state: str | None = None,
    ) -> types.CallToolResult | types.InputRequiredResult:
        """A write or an approval round: never retried, and input_required comes back to the caller."""
        client = await self.client()
        result = await client.session.call_tool(
            name,
            arguments,
            meta=meta,
            input_responses=input_responses,
            request_state=request_state,
            allow_input_required=True,
        )
        return result  # type: ignore[return-value]

    async def _with_reconnect(self, fn: Callable[[], Awaitable[Any]]) -> Any:
        try:
            return await fn()
        except Exception as e:  # pylint: disable=broad-exception-caught
            if not _is_reconnectable(e):
                raise
            logger.info("reconnecting to %s after %s", self.name, type(e).__name__)
            await self.reset()
            return await fn()


def connections_for(specs: list[ServerSpec], google_auth: GoogleAuth | None) -> dict[str, McpConnection]:
    out = {}
    for spec in specs:
        auth = google_auth.headers if (spec.google_auth and google_auth is not None) else None
        out[spec.name] = McpConnection(spec.name, spec.url, auth)
    return out


# ---- Tool catalog


@dataclasses.dataclass(frozen=True)
class Listing:
    """One server's read tools, as listed at one time."""

    server: str
    tools: tuple[types.Tool, ...]
    ttl_ms: int | None
    cache_scope: str | None
    fetched_at: float
    digest: str

    def tool(self, name: str) -> types.Tool | None:
        for t in self.tools:
            if t.name == name:
                return t
        return None


def tool_json(tool: types.Tool) -> dict[str, Any]:
    return tool.model_dump(mode="json", by_alias=True, exclude_none=True)


def listing_digest(tools: tuple[types.Tool, ...]) -> str:
    blob = json.dumps([tool_json(t) for t in tools], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


class ToolCatalog:
    """Tool lists per server, cached by the server's TTL or once per session."""

    def __init__(
        self,
        specs: list[ServerSpec],
        connections: dict[str, McpConnection],
        *,
        clock: Callable[[], float] = time.monotonic,
        max_sessions: int = 512,
        identity: str = "agent",
    ) -> None:
        self.specs = {s.name: s for s in specs}
        self._connections = connections
        self._clock = clock
        self._max = max_sessions
        self._identity = identity
        self._shared: dict[tuple[str, str], Listing] = {}
        self._per_session: collections.OrderedDict[tuple[str, str], Listing] = collections.OrderedDict()
        self._locks: dict[str, asyncio.Lock] = collections.defaultdict(asyncio.Lock)
        self.list_calls: collections.Counter[str] = collections.Counter()

    def _fresh_shared(self, server: str) -> Listing | None:
        now = self._clock()
        for scope_key in ("public", self._identity):
            entry = self._shared.get((server, scope_key))
            if entry and entry.ttl_ms and now < entry.fetched_at + entry.ttl_ms / 1000:
                return entry
        return None

    async def listing(self, server: str, session_id: str) -> Listing:
        spec = self.specs[server]
        async with self._locks[server]:
            shared = self._fresh_shared(server)
            if shared is not None:
                return shared
            per = self._per_session.get((server, session_id))
            if per is not None:
                self._per_session.move_to_end((server, session_id))
                return per
            result = await self._connections[server].list_tools()
            self.list_calls[server] += 1
            allowed = set(spec.read_tools)
            tools = tuple(sorted((t for t in result.tools if t.name in allowed), key=lambda t: t.name))
            missing = allowed - {t.name for t in tools}
            if missing:
                logger.warning("%s does not list %s", server, ", ".join(sorted(missing)))
            ttl = getattr(result, "ttl_ms", None)
            scope = getattr(result, "cache_scope", None)
            entry = Listing(server, tools, ttl, scope, self._clock(), listing_digest(tools))
            if ttl and ttl > 0:
                scope_key = self._identity if scope == "private" else "public"
                self._shared[(server, scope_key)] = entry
            else:
                self._per_session[(server, session_id)] = entry
                while len(self._per_session) > self._max:
                    self._per_session.popitem(last=False)
            return entry

    async def listings(self, session_id: str) -> tuple[dict[str, Listing], dict[str, str]]:
        """Every server's listing; servers that fail are reported, not raised."""
        names = list(self.specs)
        results = await asyncio.gather(*(self.listing(n, session_id) for n in names), return_exceptions=True)
        ok: dict[str, Listing] = {}
        errors: dict[str, str] = {}
        for name, res in zip(names, results):
            if isinstance(res, BaseException):
                logger.warning("listing tools on %s failed: %s", name, res)
                errors[name] = f"{type(res).__name__}: {res}"
            else:
                ok[name] = res
        return ok, errors


class ServerHub:
    """The servers, their connections and the catalog, shared by both modes."""

    def __init__(
        self,
        settings: Settings,
        *,
        specs: list[ServerSpec] | None = None,
        connections: dict[str, McpConnection] | None = None,
        google_auth: GoogleAuth | None = None,
    ) -> None:
        self.settings = settings
        self.specs = specs if specs is not None else server_specs(settings)
        self.owners = tool_owners(self.specs)
        self.google_auth = google_auth or GoogleAuth(settings.project)
        self.connections = connections if connections is not None else connections_for(self.specs, self.google_auth)
        self.catalog = ToolCatalog(self.specs, self.connections)

    def spec(self, server: str) -> ServerSpec:
        return self.catalog.specs[server]

    def read_allowlist(self) -> frozenset[tuple[str, str]]:
        return frozenset((s.name, t) for s in self.specs for t in s.read_tools)

    async def call_read(self, server: str, tool: str, args: dict[str, Any]) -> Any:
        """One read tool call with the agent's identity; returns the decoded data."""
        from . import adapters  # pylint: disable=import-outside-toplevel
        from . import telemetry  # pylint: disable=import-outside-toplevel

        spec = self.catalog.specs.get(server)
        if spec is None or tool not in spec.read_tools:
            raise PermissionError(f"{server}.{tool} is not a read tool of this agent")
        result = await self.connections[server].call_tool(tool, args, meta=telemetry.trace_meta())
        return adapters.decode(server, tool, result)

    async def aclose(self) -> None:
        await asyncio.gather(*(c.aclose() for c in self.connections.values()), return_exceptions=True)
