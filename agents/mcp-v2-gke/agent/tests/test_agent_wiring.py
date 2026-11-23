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

"""Agent wiring: both modes build without a model or a server, see the same read
tools, and run end to end against fake MCP servers with a scripted model."""

import asyncio
import json

import pytest
from fakes import LocalSandboxClient
from fakes import ThreadedServer
from fakes import env
from fakes import free_port
from fakes import make_fleet_server
from fakes import make_gke_server
from fakes import mcp_app
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types as genai_types

from sre_agent import agent as agent_mod
from sre_agent import servers
from sre_agent.codemode import sandbox as sandbox_mod
from sre_agent.config import Settings
from sre_agent.servers import McpConnection
from sre_agent.servers import ServerHub
from sre_agent.servers import ServerSpec


def run(coro):
    return asyncio.run(coro)


def test_both_modes_build_without_a_model_or_a_server(settings):
    rt = agent_mod.Runtime(settings)
    direct = agent_mod.build_agent("direct", rt)
    code = agent_mod.build_agent("code", rt)
    assert direct.model == code.model == "gemini-3.8-flash"
    toolsets = [t for t in direct.tools if isinstance(t, agent_mod.CatalogToolset)]
    assert [t.spec.name for t in toolsets] == ["fleet", "gke", "monitoring", "logging", "trace", "toolbox"]
    read_tools = sum(len(t.spec.read_tools) for t in toolsets)
    assert read_tools == 30  # 15 GKE + 5 Monitoring + 2 Logging + 2 Trace + 3 fleet-ops + 3 Toolbox
    names = {getattr(t, "name", None) for t in direct.tools} - {None}
    assert names == {"create_change_plan", "apply_change_plan", "wait"}
    assert {t.name for t in code.tools} == {"get_tool_stubs", "run_program", "create_change_plan",
                                           "apply_change_plan", "wait"}
    assert "wait(seconds)" in direct.instruction
    assert "parallel" in direct.instruction and settings.cluster_parent in direct.instruction
    with pytest.raises(ValueError):
        agent_mod.build_agent("other", rt)


def test_the_wait_tool_pauses_within_its_range(monkeypatch):
    from sre_agent import waiting  # pylint: disable=import-outside-toplevel

    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(waiting, "_sleep", fake_sleep)
    assert run(waiting.wait(20)) == {"waited_seconds": 20}
    capped = run(waiting.wait(600))
    assert capped["waited_seconds"] == waiting.MAX_WAIT_S == 60 and "note" in capped
    assert run(waiting.wait(0))["waited_seconds"] == 1
    assert "error" in run(waiting.wait("soon"))
    assert slept == [20, 60, 1]
    decl = waiting.make_tool()._get_declaration()  # pylint: disable=protected-access
    schema = decl.parameters_json_schema or {}
    assert decl.name == "wait" and list(schema.get("properties", {})) == ["seconds"]


def test_read_tool_names_are_unique_across_servers(settings):
    specs = servers.server_specs(Settings(**{**settings.__dict__, "gke_diagnosis_tools": True}))
    owners = servers.tool_owners(specs)
    assert len(owners) == 34 and owners["get_k8s_log_summary"] == "gke"


@pytest.fixture(scope="module")
def fake_urls():
    with ThreadedServer(mcp_app(make_fleet_server())) as fleet, \
            ThreadedServer(mcp_app(make_gke_server())) as gke, \
            ThreadedServer(mcp_app(make_fleet_server(ttl_ms=None))) as no_ttl:
        yield {"fleet": fleet.base + "/mcp", "gke": gke.base + "/mcp", "no_ttl": no_ttl.base + "/mcp"}


def fake_runtime(urls, tmp_path, bridge_port):
    settings = Settings(project="example-project", cluster="c", cluster_location="l",
                        bridge_url=f"http://127.0.0.1:{bridge_port}", run_timeout_s=30)
    specs = [
        ServerSpec("fleet", "fake fleet", urls["fleet"], ("get_service_health", "get_pod_status")),
        ServerSpec("gke", "fake GKE", urls["gke"], ("get_node_pool",)),
    ]
    hub = ServerHub(settings, specs=specs, connections={s.name: McpConnection(s.name, s.url) for s in specs})
    boxes = sandbox_mod.SessionSandboxes(settings, client=LocalSandboxClient(tmp_path))
    return agent_mod.Runtime(settings, hub=hub, sandboxes=boxes)


class Session:
    def __init__(self, sid):
        self.id = sid


class Ctx:
    """Enough of a ReadonlyContext for get_tools: the session id."""

    def __init__(self, sid):
        self.session = Session(sid)


def test_catalog_caches_by_ttl_or_once_per_session(fake_urls):
    async def go():
        specs = [ServerSpec("fleet", "f", fake_urls["fleet"], ("get_service_health",)),
                 ServerSpec("plain", "p", fake_urls["no_ttl"], ("get_service_health",))]
        conns = {s.name: McpConnection(s.name, s.url) for s in specs}
        clock = [0.0]
        catalog = servers.ToolCatalog(specs, conns, clock=lambda: clock[0])
        try:
            a = await catalog.listing("fleet", "s1")
            assert a.ttl_ms == 300000 and [t.name for t in a.tools] == ["get_service_health"]
            await catalog.listing("fleet", "s2")  # another session, still within the TTL
            clock[0] += 299
            await catalog.listing("fleet", "s3")
            assert catalog.list_calls["fleet"] == 1
            clock[0] += 2  # past 300 s
            await catalog.listing("fleet", "s3")
            assert catalog.list_calls["fleet"] == 2

            await catalog.listing("plain", "s1")
            await catalog.listing("plain", "s1")
            assert catalog.list_calls["plain"] == 1  # no TTL: once per session
            await catalog.listing("plain", "s2")
            assert catalog.list_calls["plain"] == 2
        finally:
            for c in conns.values():
                await c.aclose()

    run(go())


def test_direct_toolsets_list_only_read_tools_from_the_catalog(fake_urls, tmp_path):
    async def go():
        rt = fake_runtime(fake_urls, tmp_path, free_port())
        direct = agent_mod.build_agent("direct", rt)
        try:
            fleet_ts = next(t for t in direct.tools if isinstance(t, agent_mod.CatalogToolset) and t.spec.name == "fleet")
            tools = await fleet_ts.get_tools(Ctx("s1"))
            assert sorted(t.name for t in tools) == ["get_pod_status", "get_service_health"]  # no apply_change_plan
            again = await fleet_ts.get_tools(Ctx("s1"))
            assert [id(t) for t in tools] == [id(t) for t in again]  # built once per listing
            decl = tools[0]._get_declaration()  # pylint: disable=protected-access
            assert decl.name in ("get_pod_status", "get_service_health")
        finally:
            await rt.aclose()

    run(go())


class CodeModeLlm(BaseLlm):
    """Asks for stubs, runs one program, then answers with what the program printed."""

    model: str = "scripted-code"
    seen_instruction: str = ""

    async def generate_content_async(self, llm_request, stream=False):
        system = llm_request.config.system_instruction if llm_request.config else None
        CodeModeLlm.seen_instruction = str(system)
        responses = [p.function_response for c in llm_request.contents for p in (c.parts or [])
                     if p.function_response is not None]
        if not responses:
            part = genai_types.Part(function_call=genai_types.FunctionCall(
                name="get_tool_stubs", args={"names": ["fleet.get_pod_status", "gke.get_node_pool"]}))
        elif responses[-1].name == "get_tool_stubs":
            code = ("import json\nfrom tools import fleet, gke, parallel\n"
                    "pods, pool = parallel(lambda: fleet.get_pod_status(service='chat-api'),\n"
                    "                      lambda: gke.get_node_pool(name='projects/p/locations/l/clusters/c/nodePools/l4'))\n"
                    "print(json.dumps({'oom': [p['name'] for p in pods['pods'] if p['last_termination_reason'] == 'OOMKilled'],"
                    " 'max_nodes': pool['nodePool']['autoscaling']['maxNodeCount']}))\n")
            part = genai_types.Part(function_call=genai_types.FunctionCall(name="run_program", args={"code": code}))
        else:
            part = genai_types.Part(text="answer: " + responses[-1].response["stdout"].strip())
        yield LlmResponse(content=genai_types.Content(role="model", parts=[part]))


class DirectLlm(BaseLlm):
    """Calls two read tools in one turn, then answers with what came back."""

    model: str = "scripted-direct"

    async def generate_content_async(self, llm_request, stream=False):
        responses = [p.function_response for c in llm_request.contents for p in (c.parts or [])
                     if p.function_response is not None]
        if not responses:
            parts = [
                genai_types.Part(function_call=genai_types.FunctionCall(name="get_pod_status", args={"service": "chat-api"})),
                genai_types.Part(function_call=genai_types.FunctionCall(
                    name="get_node_pool", args={"name": "projects/p/locations/l/clusters/c/nodePools/l4"})),
            ]
        else:
            by_name = {r.name: r.response for r in responses}
            parts = [genai_types.Part(text="answer: " + json.dumps(by_name, sort_keys=True))]
        yield LlmResponse(content=genai_types.Content(role="model", parts=parts))


def _texts(events):
    return [p.text for e in events if e.content for p in e.content.parts or [] if p.text]


def test_code_mode_end_to_end_with_a_scripted_model(fake_urls, tmp_path):
    async def go():
        port = free_port()
        rt = fake_runtime(fake_urls, tmp_path, port)
        await rt.bridge.start("127.0.0.1", port)
        code_agent = agent_mod.build_agent("code", rt)
        code_agent.model = CodeModeLlm()
        runner = InMemoryRunner(agent=code_agent, app_name="code")
        try:
            session = await runner.session_service.create_session(app_name="code", user_id="u")
            events = [e async for e in runner.run_async(
                user_id="u", session_id=session.id,
                new_message=genai_types.Content(role="user", parts=[genai_types.Part(text="why do pods restart?")]))]
            answer = _texts(events)[-1]
            assert json.loads(answer[len("answer: "):]) == {"oom": ["chat-api-a"], "max_nodes": 1}
            assert "fleet.get_pod_status(service): " in CodeModeLlm.seen_instruction
            assert "gke.get_node_pool(name): " in CodeModeLlm.seen_instruction
            assert rt.bridge.active_runs == 0
        finally:
            await runner.close()
            await rt.aclose()

    run(go())


def test_direct_mode_end_to_end_gets_decoded_data(fake_urls, tmp_path):
    async def go():
        rt = fake_runtime(fake_urls, tmp_path, free_port())
        direct = agent_mod.build_agent("direct", rt)
        direct.model = DirectLlm()
        runner = InMemoryRunner(agent=direct, app_name="direct")
        try:
            with env(ADK_ENABLE_MCP_MODERN_PROTOCOL="1"):
                session = await runner.session_service.create_session(app_name="direct", user_id="u")
                events = [e async for e in runner.run_async(
                    user_id="u", session_id=session.id,
                    new_message=genai_types.Content(role="user", parts=[genai_types.Part(text="check")]))]
            answer = json.loads(_texts(events)[-1][len("answer: "):])
            # The model got the structured data once, with the GKE JSON string decoded.
            assert answer["get_node_pool"]["nodePool"]["autoscaling"]["maxNodeCount"] == 1
            assert answer["get_pod_status"]["pods"][0]["last_termination_reason"] == "OOMKilled"
            assert "content" not in answer["get_pod_status"]
        finally:
            await runner.close()
            await rt.aclose()

    run(go())
